import threading
import time
import unittest
from unittest import mock

import _setup  # noqa: F401
from qcli import agents
from qcli.agents import Agent, Agents, report_text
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

    def script(self, *replies, seen=None):
        it = iter(replies)

        def complete(agent, messages, specs):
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
            out = self.box.call("delegate", '{"tasks": ["a", "b", "c"]}')
        self.assertEqual(peak[0], 3)
        for t in ("a", "b", "c"):
            self.assertIn(f"report for {t}", out)
        self.assertEqual(self.m.take_finished(), [])   # delegated results aren't background notices
        self.assertIn("delegate", [s["function"]["name"] for s in self.box.specs()])

    def test_report_text(self):
        a = Agent(3, "count files", self.m, True)
        a.status, a.report, a.ended = "done", "7 files", a.started + 2
        txt = report_text([a])
        self.assertIn("helper agent 3", txt)
        self.assertIn("Task: count files", txt)
        self.assertIn("7 files", txt)

    def test_limits(self):
        self.assertLessEqual(agents.DELEGATE_SPEC["function"]["parameters"]["properties"]["tasks"]["maxItems"],
                             agents.MAX_PARALLEL)


if __name__ == "__main__":
    unittest.main()
