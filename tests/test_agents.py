import json
import threading
import time
import unittest
from unittest import mock

import _setup  # noqa: F401
from qcli import agents
from qcli.agents import Agent, Agents, clean_plan, report_text, waves
from qcli.server import Connection
from qcli.tools import Toolbox


class FakeTool:
    def __init__(self, name, auto, fn=lambda a: "ok"):
        self.name = self.qname = name
        self.auto, self.fn = auto, fn
        self.description, self.schema = name, {"type": "object", "properties": {}}
        self.server = type("S", (), {"name": "local"})()
        self.calls = []

    def call(self, args):
        self.calls.append(args)
        return self.fn(args)


def tool_call(name, args="{}"):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": name, "arguments": args}}]}


class AgentsTest(unittest.TestCase):
    def setUp(self):
        self.read = FakeTool("read_file", True, lambda a: "file says 42")
        self.shell = FakeTool("run_shell", False)
        self.box = Toolbox({}, [], [self.read, self.shell])
        self.m = Agents(lambda: Connection(), self.box, "low", max_rounds=5)
        self.m.nudge = False

    def script(self, *replies, seen=None):
        it = iter(replies)

        def complete(agent, messages, specs, think=None, fmt=None):
            if seen is not None:
                seen.append(([s["function"]["name"] for s in specs], list(messages)))
            r = next(it)
            return r(agent) if callable(r) else r
        return mock.patch.object(Agent, "_complete", complete)

    def wait(self, a):
        a.thread.join(10)
        self.assertNotEqual(a.status, "running")

    def test_only_auto_approved_tools(self):
        self.assertEqual(set(self.m.tools()), {"read_file"})
        self.box.always.add("run_shell")   # said [a]lways this session
        self.assertEqual(set(self.m.tools()), {"read_file", "run_shell"})
        self.box.enabled = False
        self.assertEqual(self.m.tools(), {})

    def test_tool_loop_then_report(self):
        seen = []
        with self.script(tool_call("read_file", '{"path": "x"}'),
                         {"role": "assistant", "content": "The answer is 42."}, seen=seen):
            a = self.m.start("find the answer")
            self.wait(a)
        self.assertEqual(a.status, "done")
        self.assertEqual(a.report, "The answer is 42.")
        self.assertEqual(a.tool_calls, 1)
        self.assertEqual(self.read.calls, [{"path": "x"}])
        self.assertEqual(seen[0][0], ["read_file"])                 # never offered run_shell
        self.assertEqual(seen[1][1][-1]["content"], "file says 42")  # tool result fed back

    def test_unapproved_tool_refused(self):
        with self.script(tool_call("run_shell", '{"command": "rm -rf /"}'),
                         {"role": "assistant", "content": "couldn't"}):
            a = self.m.start("do something")
            self.wait(a)
        self.assertEqual(self.shell.calls, [])

    def test_failure_reported(self):
        def boom(agent):
            raise RuntimeError("model error (500)")
        with self.script(boom):
            a = self.m.start("x")
            self.wait(a)
        self.assertEqual(a.status, "failed")
        self.assertIn("500", a.report)

    def test_stop(self):
        gate = threading.Event()

        def slow(agent):
            gate.wait(5)
            return tool_call("read_file")
        with self.script(slow, {"role": "assistant", "content": "late"}):
            a = self.m.start("long job")
            time.sleep(0.1)
            a.stop()
            gate.set()
            self.wait(a)
        self.assertEqual(a.status, "stopped")

    def test_background_notices_once(self):
        with self.script({"role": "assistant", "content": "done!"}):
            a = self.m.start("bg")
            self.wait(a)
        self.assertEqual(self.m.take_finished(), [a])
        self.assertEqual(self.m.take_finished(), [])

    def test_delegate_runs_in_parallel(self):
        running, peak, lock = [0], [0], threading.Lock()

        def work(agent):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.3)
            with lock:
                running[0] -= 1
            return {"role": "assistant", "content": f"report for {agent.task}"}
        with self.script(work, work, work):
            self.box.agents = self.m
            out = report_text(self.m.run_batch(["a", "b", "c"]))
        self.assertEqual(peak[0], 3)
        for t in ("a", "b", "c"):
            self.assertIn(f"report for {t}", out)
        self.assertEqual(self.m.take_finished(), [])   # delegated results aren't background notices
        self.assertIn("delegate", [s["function"]["name"] for s in self.box.specs()])
        self.assertNotIn("tasks", agents.DELEGATE_SPEC["function"]["parameters"]["properties"])

    def test_report_text(self):
        a = Agent(3, "count files", self.m, True)
        a.status, a.report, a.ended = "done", "7 files", a.started + 2
        txt = report_text([a])
        self.assertIn("helper agent 3", txt)
        self.assertIn("Task: count files", txt)
        self.assertIn("7 files", txt)

    def test_clean_plan(self):
        raw = json.dumps({"split": True, "reason": "r", "parts": [
            {"task": "a", "depends_on": [2, 5]},          # forward/out of range: dropped
            {"task": " ", "depends_on": []},              # empty: dropped
            {"task": "b", "depends_on": [1, 1]},
            {"task": "c", "depends_on": [1, 2]}]})
        plan = clean_plan(raw)
        self.assertEqual([p["task"] for p in plan["parts"]], ["a", "b", "c"])
        self.assertEqual([p["depends_on"] for p in plan["parts"]], [[], [0], [0, 1]])
        self.assertEqual(waves(plan["parts"]), [0, 1, 2])
        self.assertFalse(clean_plan("not json")["split"])
        one = clean_plan(json.dumps({"split": True, "reason": "", "parts": [{"task": "x", "depends_on": []}]}))
        self.assertFalse(one["split"])                    # one part isn't a split

    def plan(self, parts, split=True):
        return {"role": "assistant", "content": json.dumps({"split": split, "reason": "because", "parts": parts})}

    def test_lead_splits_runs_waves_and_combines(self):
        seen = []

        def by_task(agent):
            last = seen[-1][1][-1]["content"]
            if "Combine" in seen[-1][1][0]["content"]:
                return {"role": "assistant", "content": "combined answer"}
            if "Your task: write summary" in last:
                assert "report A" in last and "report B" in last, last   # dependency results given
                return {"role": "assistant", "content": "summary done"}
            return {"role": "assistant", "content": "report A" if "read a" in last else "report B"}
        parts = [{"task": "read a", "depends_on": []}, {"task": "read b", "depends_on": []},
                 {"task": "write summary", "depends_on": [1, 2]}]
        with self.script({"role": "assistant", "content": "ready to plan"}, self.plan(parts),
                         by_task, by_task, by_task, by_task, seen=seen):
            lead = self.m.lead("summarize a and b")
            lead.thread.join(10)
            for c in lead.children:
                c.thread.join(10)
        self.assertEqual(lead.status, "done", lead.report)
        self.assertEqual(lead.report, "combined answer")
        self.assertEqual([c.task for c in lead.children], ["read a", "read b", "write summary"])
        self.assertTrue(all(c.status == "done" for c in lead.children))
        self.assertEqual(self.m.running(), [])

    def test_lead_without_split_does_it_alone(self):
        with self.script({"role": "assistant", "content": "ready"}, self.plan([], split=False),
                         {"role": "assistant", "content": "small answer"}):
            lead = self.m.lead("what is in x?")
            lead.thread.join(10)
        self.assertEqual(lead.report, "small answer")
        self.assertEqual(lead.children, [])

    def test_delegate_goal_returns_reports(self):
        parts = [{"task": "p1", "depends_on": []}, {"task": "p2", "depends_on": []}]
        self.box.agents = self.m
        with self.script({"role": "assistant", "content": "ready"}, self.plan(parts),
                         {"role": "assistant", "content": "r-one"}, {"role": "assistant", "content": "r-two"}):
            out = self.box.call("delegate", '{"goal": "do both"}')
        self.assertIn("Goal: do both", out)
        self.assertIn("r-one", out)
        self.assertIn("r-two", out)

    def test_unchecked_answer_is_sent_back_once(self):
        self.m.nudge = True
        seen = []
        with self.script({"role": "assistant", "content": "guess"}, tool_call("read_file", '{"path": "x"}'),
                         {"role": "assistant", "content": "checked: 42"}, seen=seen):
            a = self.m.start("what does x say?")
            self.wait(a)
        self.assertEqual(a.report, "checked: 42")
        self.assertIn("without looking anything up", seen[1][1][-1]["content"])

    def test_named_files_are_handed_over(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("the secret word is tulip")
        seen = []
        self.m.nudge = True
        with self.script({"role": "assistant", "content": "tulip"}, seen=seen):
            a = self.m.start(f"What word is in {d}/notes.txt?")
            self.wait(a)
        self.assertIn("the secret word is tulip", seen[0][1][1]["content"])
        self.assertEqual(a.report, "tulip")           # no nudge: it had the file

    def test_scout_finds_named_things(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        os.mkdir(os.path.join(d, "sub"))
        with open(os.path.join(d, "a.py"), "w") as f:
            f.write("x = 1\n")
        found, bases = agents.scout(f"review a.py and sub in {d}, then report")
        self.assertEqual(bases, [d])
        self.assertIn(os.path.join(d, "a.py"), found)
        self.assertIn(os.path.join(d, "sub") + "/", found)
        self.assertEqual(agents.find_paths("say hello, then stop."), [])

    def test_cover_adds_dropped_files(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        for n in ("a.py", "b.py", "c.py"):
            open(os.path.join(d, n), "w").close()
        plan = clean_plan(json.dumps({"reason": "", "parts": [
            {"task": f"explain {d}/a.py", "depends_on": []}, {"task": "explain b.py", "depends_on": []}]}))
        named = [os.path.join(d, n) for n in ("a.py", "b.py", "c.py")]
        agents.cover(plan, named)
        tasks = " ".join(p["task"] for p in plan["parts"])
        self.assertIn(f"{d}/c.py", tasks)
        self.assertEqual(tasks.count("a.py"), 1)

    def test_limits(self):
        self.assertLessEqual(agents.PLAN_SCHEMA["properties"]["parts"]["maxItems"], agents.MAX_PARTS)


if __name__ == "__main__":
    unittest.main()
