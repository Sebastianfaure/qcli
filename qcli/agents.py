"""Helper agents: work done behind the scenes, in fresh contexts, split up intelligently.

A *lead* agent takes a goal and
  1. scouts: looks around with read-only tools (list folders, check files) so the plan fits
     what is actually there,
  2. plans: decides whether splitting helps at all, and if so writes self-contained parts and
     which parts need others' results first (a structured JSON plan the model must follow),
  3. runs the parts in waves: independent parts in parallel, dependent ones fed the reports
     they wait on,
  4. combines the reports into one answer (or hands them back to the main chat to combine).

Used two ways: the model calls `delegate`, or you start one with /agent GOAL and keep chatting.
Everything runs on the same llama-server, which answers up to 4 requests at once. Agents only
use tools that need no approval, so they can read and search but never write or run commands.
"""
import json
import os
import re
import threading
import time

from .chat import EFFORTS
from .server import UnixHTTPConnection

MAX_PARALLEL = 4          # requests at once (llama-server's default slot count)
MAX_PARTS = MAX_PARALLEL  # parts in a plan: no more than can run at once
SCOUT_ROUNDS = 2          # tool rounds the planner may spend looking around (only if needed)
GIVE_FILES = 12000        # characters of named files handed to an agent up front (~3k tokens)
LIST_LIMIT = 60           # entries shown per folder while scouting
MAX_RESULT = 8000         # per tool result inside an agent
REPORT_LIMIT = 6000       # what one agent hands back
COMBINED_LIMIT = 16000    # a lead's combined answer
DEP_LIMIT = 3000          # how much of each earlier report a dependent part is given

WORKER = ("You are a helper agent working on one part of a bigger job for the main assistant, who "
          "will read your final answer. Work independently: use your tools when the task needs "
          "information, without asking questions. Then reply with a concise report of what you "
          "found or produced, with the specific details (names, paths, numbers, quotes) needed. "
          "Only report what you actually read or saw with your tools: never guess what a file or "
          "folder contains. If you couldn't find or read something, say so plainly. No preamble.")

PLANNER = ("You are the lead of a small team of helper agents. Your job is to plan, not to do the "
           "work. If you don't yet know what the goal refers to, use your read-only tools briefly to "
           "find out (for example list a folder). Then say 'ready to plan'.")

NUDGE = ("You answered without looking anything up. If your task is about files, folders or anything "
         "else your tools can check, use them now and base your report on what you find. If it truly "
         "needs no lookup, give your answer again.")

PLAN_RULES = (f"Now output the plan as JSON: a list of parts for helper agents, who work in parallel "
              f"and each start with no context.\n"
              f"- When the goal covers several separate items (files, folders, projects, questions, "
              f"topics), give each item its own part (group small items so there are at most "
              f"{MAX_PARTS} parts). This is the usual case: smaller parts are faster and more accurate.\n"
              f"- Give exactly one part (the whole goal) only when it is one small thing, or its steps "
              f"truly can't be separated.\n"
              f"- Each part is self-contained: full absolute paths and exact names, and what to report.\n"
              f"- Don't add a part that only combines, compares or summarizes the others: that is done "
              f"for you afterwards, with all the reports.\n"
              f"- Don't add a part that only finds or lists things you already found while looking "
              f"around: put those exact paths straight into the parts.\n"
              f"- depends_on: numbers (1-based) of earlier parts whose results a part truly needs. "
              f"Almost always empty.")

PLAN_SCHEMA = {"type": "object", "properties": {
    "reason": {"type": "string"},
    "parts": {"type": "array", "minItems": 1, "maxItems": MAX_PARTS, "items": {"type": "object", "properties": {
        "task": {"type": "string"},
        "depends_on": {"type": "array", "items": {"type": "integer"}}},
        "required": ["task", "depends_on"]}}},
    "required": ["reason", "parts"]}

COMBINE = ("Combine these reports from your helper agents into one complete answer to the goal. "
           "Keep every specific detail that matters, resolve overlaps, and say plainly if a part "
           "failed or something is missing. Use only what the reports say: add no facts of your own. "
           "No preamble.")

DELEGATE_SPEC = {"type": "function", "function": {
    "name": "delegate",
    "description": "Hand a big job to helper agents that work behind the scenes in fresh contexts "
                   "with read-only tools (read files, list folders, search). Give a goal: a lead agent "
                   "looks around, splits it into parts where that helps, runs independent parts in "
                   "parallel, and returns their reports. Use it for work that needs a lot of reading "
                   "or several separate investigations, not for simple questions. Describe the whole "
                   "job in one goal; don't split it yourself.",
    "parameters": {"type": "object", "properties": {
        "goal": {"type": "string", "description": "the whole job, with every path and detail it needs"}},
        "required": ["goal"]}}}


class Agent:
    def __init__(self, num, task, manager, background, kind="worker", parent=None, context=""):
        self.num, self.task, self.m, self.background = num, task, manager, background
        self.kind, self.parent, self.context = kind, parent, context
        self.bases = list(parent.bases) if parent else []  # folders the goal is about
        self.status = "running"          # running | waiting | done | failed | stopped
        self.report = ""
        self.started = time.time()
        self.ended = None
        self.tokens = 0
        self.tool_calls = 0
        self.activity = "starting"
        self.plan = None                 # lead: {"split", "reason", "parts": [{"task", "depends_on"}]}
        self.children = []
        self.combine = True              # lead: write one combined answer (False: return the reports)
        self.seen = False
        self._stop = threading.Event()
        self._conn = None
        self.thread = None

    @property
    def secs(self):
        return (self.ended or time.time()) - self.started

    @property
    def live(self):
        return self.status in ("running", "waiting")

    def stop(self):
        self._stop.set()
        for c in self.children:
            c.stop()
        conn = self._conn
        if conn:
            try:
                conn.close()  # stops generation on the server
            except OSError:
                pass

    # ------------------------------------------------------------------ running
    def run(self):
        try:
            self.report = self._lead() if self.kind == "lead" else self._work(self.task, self.context)
            self.status = "stopped" if self._stop.is_set() else "done"
        except Exception as e:
            if self._stop.is_set():
                self.status = "stopped"
            else:
                self.status, self.report = "failed", f"{type(e).__name__}: {e}"
        finally:
            self.ended = time.time()
            self.m._changed_now()

    def _work(self, task, context=""):
        """Do a task with read-only tools; return the report."""
        tools = self.m.tools()
        specs = _specs(tools)
        given = give_files(task, self.bases)
        prompt = f"{context}\n\n---\n\nYour task: {task}" if context else task
        if given:
            prompt += "\n\nThe files your task names, already read for you:\n\n" + given
        messages = [{"role": "system", "content": WORKER}, {"role": "user", "content": prompt}]
        nudged = False
        for _ in range(self.m.max_rounds):
            if self._stop.is_set():
                return ""
            self.activity = "reading" if given and not self.tool_calls else "thinking"
            msg = self._complete(messages, specs)
            calls = msg.get("tool_calls") or []
            if not calls:
                text = (msg.get("content") or "").strip()
                if self.m.nudge and specs and not given and not self.tool_calls and not nudged:
                    nudged = True  # answered without looking anything up: one push to check first
                    messages += [{"role": "assistant", "content": text}, {"role": "user", "content": NUDGE}]
                    continue
                return _clip(text, REPORT_LIMIT)
            self._run_tools(tools, messages, msg, calls)
        messages.append({"role": "user", "content": "Stop using tools now and write your report."})
        return _clip((self._complete(messages, []).get("content") or "").strip(), REPORT_LIMIT)

    def _lead(self):
        self.activity = "looking around"
        self.plan = self._make_plan()
        parts = self.plan["parts"]
        if self._stop.is_set():
            return ""
        if not self.plan["split"] or len(parts) < 2:
            self.activity = "working"
            return self._work(self.task)
        self.status, self.activity = "waiting", f"running {len(parts)} parts"
        self._run_parts(parts)
        if self._stop.is_set():
            return ""
        self.status = "running"
        if not self.combine:
            return report_text(self.children, goal=self.task)
        self.activity = "combining"
        msg = self._complete([{"role": "system", "content": COMBINE},
                              {"role": "user", "content": f"Goal: {self.task}\n\n{report_text(self.children)}"}],
                             [], think=False)
        return _clip((msg.get("content") or "").strip(), COMBINED_LIMIT)

    def _make_plan(self):
        found, self.bases = scout(self.task)
        messages = [{"role": "system", "content": PLANNER},
                    {"role": "user", "content": f"Goal: {self.task}"
                     + (f"\n\nWhat is there (already looked up for you):\n{found}" if found else "")}]
        tools = self.m.tools()
        specs = _specs(tools) if not found else []   # look around with tools only if nothing was found
        for _ in range(SCOUT_ROUNDS if specs else 0):
            if self._stop.is_set():
                break
            msg = self._complete(messages, specs, think=False)
            calls = msg.get("tool_calls") or []
            if not calls:
                messages.append({"role": "assistant", "content": msg.get("content") or ""})
                break
            self._run_tools(tools, messages, msg, calls)
        self.activity = "planning"
        messages.append({"role": "user", "content": PLAN_RULES})
        fmt = {"type": "json_schema", "json_schema": {"name": "plan", "schema": PLAN_SCHEMA}}
        raw = self._complete(messages, [], think=False, fmt=fmt).get("content") or "{}"
        return cover(clean_plan(raw), [p for p in find_paths(self.task, self.bases) if os.path.isfile(p)])

    def _run_parts(self, parts):
        """Start each part once the parts it depends on have finished."""
        kids = [None] * len(parts)
        while not self._stop.is_set():
            for i, p in enumerate(parts):
                if kids[i] is None and all(kids[d] is not None and not kids[d].live for d in p["depends_on"]):
                    deps = [kids[d] for d in p["depends_on"]]
                    context = ""
                    if deps:
                        context = (f"The overall goal: {self.task}\n\nResults from earlier parts you build on:\n\n"
                                   + report_text(deps, limit=DEP_LIMIT))
                    kids[i] = self.m.start(p["task"], background=False, parent=self, context=context)
            if all(k is not None and not k.live for k in kids):
                return
            self.m.wait(0.5)

    def _run_tools(self, tools, messages, msg, calls):
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for call in calls:
            fn = call.get("function") or {}
            self.tool_calls += 1
            self.activity = (fn.get("name") or "?").split("__")[-1]
            messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                             "content": self._call_tool(tools, fn.get("name"), fn.get("arguments"))})

    def _complete(self, messages, specs, think=None, fmt=None):
        srv = self.m.server()
        on, budget = EFFORTS[self.m.effort]
        on = on if think is None else think
        body = {"messages": messages, "stream": False, "chat_template_kwargs": {"enable_thinking": on}}
        if on and budget > 0:
            body["thinking_budget_tokens"] = budget
        if specs:
            body["tools"] = specs
        if fmt:
            body["response_format"] = fmt
        with self.m.slots:  # never more requests at once than the server has slots
            if self._stop.is_set():
                return {"content": ""}
            conn = UnixHTTPConnection(srv.sock, timeout=900)
            self._conn = conn
            try:
                conn.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
                r = conn.getresponse()
                data = r.read()
            finally:
                self._conn = None
                conn.close()
        srv.touch()
        if r.status != 200:
            try:
                detail = json.loads(data)["error"]["message"]
            except Exception:
                detail = data.decode(errors="replace")[:300]
            raise RuntimeError(f"model error ({r.status}): {detail}")
        reply = json.loads(data)
        self.tokens += (reply.get("usage") or {}).get("completion_tokens", 0)
        return reply["choices"][0]["message"]

    @staticmethod
    def _call_tool(tools, name, raw):
        tool = tools.get(name)
        if not tool:
            return f"error: {name} isn't available to helper agents (they can only read)"
        try:
            args = json.loads(raw or "{}")
            result = tool.call(args if isinstance(args, dict) else {})
        except Exception as e:
            result = f"error: {e}"
        return _clip(result, MAX_RESULT)


class Agents:
    """Starts, tracks and reports on helper agents for one q session."""

    def __init__(self, server_getter, toolbox, effort="low", max_rounds=12):
        self.server, self.toolbox = server_getter, toolbox
        self.effort, self.max_rounds = effort, max_rounds
        self.all = []
        self.nudge = True  # send back agents that answer without looking anything up
        self.slots = threading.Semaphore(MAX_PARALLEL)
        self._cond = threading.Condition()

    def tools(self):
        """Only tools that never need approval."""
        if not self.toolbox.enabled:
            return {}
        return {q: t for q, t in self.toolbox.index.items() if t.auto or q in self.toolbox.always}

    def start(self, task, background=True, kind="worker", parent=None, context="", combine=True):
        with self._cond:
            a = Agent(len(self.all) + 1, task, self, background, kind, parent, context)
            a.combine = combine
            self.all.append(a)
            if parent:
                parent.children.append(a)
        a.thread = threading.Thread(target=a.run, daemon=True, name=f"agent-{a.num}")
        a.thread.start()
        return a

    def lead(self, goal, background=True, combine=True):
        return self.start(goal, background, kind="lead", combine=combine)

    def wait(self, timeout):
        with self._cond:
            self._cond.wait(timeout)

    def _changed_now(self):
        with self._cond:
            self._cond.notify_all()

    def running(self):
        """Live top-level agents (a lead's parts count as part of it)."""
        return [a for a in self.all if a.live and a.parent is None]

    def get(self, num):
        return self.all[num - 1] if 0 < num <= len(self.all) else None

    def stop_all(self):
        for a in self.all:
            if a.live:
                a.stop()

    def take_finished(self):
        """Background agents that finished since we last told the user."""
        out = [a for a in self.all if a.background and not a.live and not a.seen]
        for a in out:
            a.seen = True
        return out

    def run_batch(self, tasks, progress=None):
        """Run given tasks in parallel and wait (delegate with explicit tasks)."""
        return self._wait_for([self.start(t, background=False) for t in tasks], progress)

    def run_lead(self, goal, progress=None):
        """Plan and run a goal, returning the lead once done (delegate with a goal)."""
        return self._wait_for([self.lead(goal, background=False, combine=False)], progress)[0]

    def _wait_for(self, batch, progress):
        try:
            while any(a.live for a in batch):
                if progress:
                    progress(batch)
                self.wait(0.5)
        except KeyboardInterrupt:
            for a in batch:
                a.stop()
            raise
        for a in batch:
            a.seen = True
        return batch


def clean_plan(raw):
    """Parse and sanity-check a plan: drop empty parts and impossible dependencies."""
    try:
        plan = json.loads(raw)
        if not isinstance(plan, dict):
            raise ValueError
    except ValueError:
        return {"split": False, "reason": "no usable plan", "parts": []}
    parts = []
    for p in (plan.get("parts") or [])[:MAX_PARTS]:
        task = str((p or {}).get("task") or "").strip()
        if not task:
            continue
        deps = sorted({d - 1 for d in (p.get("depends_on") or [])
                       if isinstance(d, int) and 1 <= d <= len(parts)})  # only earlier parts: no cycles
        parts.append({"task": task, "depends_on": deps})
    split = len(parts) >= 2 and plan.get("split", True) is not False
    return {"split": split, "reason": str(plan.get("reason") or ""), "parts": parts if split else []}


def cover(plan, named):
    """Make sure every file the goal names is in some part: planners sometimes drop one."""
    if not plan["split"]:
        return plan
    parts = plan["parts"]
    for path in named:
        name = os.path.basename(path)
        if any(path in p["task"] or re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", p["task"]) for p in parts):
            continue
        lightest = min((p for p in parts if not p["depends_on"]), default=parts[-1],
                       key=lambda p: len(find_paths(p["task"])))
        lightest["task"] += f" Also do the same for {path}."
    return plan


def waves(parts):
    """Group parts into the waves they run in (for showing the plan)."""
    level = []
    for p in parts:
        level.append(1 + max((level[d] for d in p["depends_on"]), default=-1))
    return level


def report_text(agents, goal=None, limit=None):
    """How finished agents' reports are given to a model."""
    parts = [f"Goal: {goal}"] if goal else []
    for a in agents:
        head = f"[helper agent {a.num} — {a.status}, {a.secs:.0f}s, {a.tool_calls} tool calls]\nTask: {a.task}"
        body = a.report or "(no report)"
        parts.append(f"{head}\nReport:\n{_clip(body, limit) if limit else body}")
    return "\n\n".join(parts)


_PATH = re.compile(r"(?<![\w@])((?:~|\.{1,2})?/?[\w.\-]+(?:/[\w.\-]+)*/?)")


def find_paths(text, bases=()):
    """Existing files and folders a text names: absolute, ~/..., or relative to a base folder."""
    out = []
    for m in _PATH.finditer(text):
        tok = m.group(1).rstrip(".,;:")
        if "/" not in tok and "." not in tok.strip("."):
            continue  # plain words aren't paths
        cands = [os.path.expanduser(tok)] if tok.startswith(("/", "~")) else \
            [os.path.join(b, tok) for b in bases] + [os.path.abspath(tok)]
        for c in cands:
            c = os.path.normpath(c)
            if os.path.exists(c) and c != "/" and c not in out:
                out.append(c)
                break
    return out


def scout(goal):
    """Look up what the goal names, without the model. Returns (description, base folders)."""
    paths = find_paths(goal)
    bases = [p for p in paths if os.path.isdir(p)]
    paths = find_paths(goal, bases)  # again, now resolving names relative to folders it mentions
    lines = []
    for p in paths:
        if os.path.isdir(p):
            try:
                names = sorted(os.listdir(p))
            except OSError as e:
                lines.append(f"{p}/: can't list ({e.strerror})")
                continue
            shown = [n for n in names if not n.startswith(".") and n != "__pycache__"]
            lines.append(f"{p}/ ({len(shown)} entries):")
            for n in shown[:LIST_LIMIT]:
                full = os.path.join(p, n)
                lines.append(f"  {full}/" if os.path.isdir(full) else f"  {full} ({_size(full)})")
            if len(shown) > LIST_LIMIT:
                lines.append(f"  … and {len(shown) - LIST_LIMIT} more")
        else:
            lines.append(f"{p} ({_size(p)})")
    return "\n".join(lines), bases


def give_files(task, bases):
    """Read the text files a task names, so the agent starts from the real contents."""
    out, room = [], GIVE_FILES
    for p in find_paths(task, bases):
        if not os.path.isfile(p) or room <= 0:
            continue
        try:
            with open(p, "rb") as f:
                data = f.read(room + 1)
        except OSError:
            continue
        if b"\0" in data[:4096]:
            continue  # binary
        text = data.decode(errors="replace")
        clipped = len(text) > room
        text = text[:room]
        room -= len(text)
        out.append(f"===== {p} =====\n{text}" + ("\n…[cut: the rest is longer; read_file for more]" if clipped else ""))
    return "\n\n".join(out)


def _size(path):
    try:
        n = os.path.getsize(path)
    except OSError:
        return "?"
    return f"{n} bytes" if n < 1024 else f"{n / 1024:.1f} KB"


def _specs(tools):
    return [{"type": "function", "function": {
        "name": t.qname, "description": t.description or t.name, "parameters": t.schema}} for t in tools.values()]


def _clip(text, n):
    return text if len(text) <= n else text[:n] + f"\n…[truncated, {len(text) - n} more chars]"
