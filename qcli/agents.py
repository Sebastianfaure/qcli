"""Subagents: helpers that work on a task in their own fresh context, behind the scenes.

- The model can call `delegate` to hand off independent subtasks; they run in parallel and
  only their short reports come back, which keeps the main conversation small.
- You can start one with /agent TASK and keep chatting; its report joins your next message.

Agents run on the same model server (llama-server serves several requests at once), and only
use tools that need no approval (auto-approved ones): they can read and search, never write
files or run commands, because nobody is there to say yes.
"""
import json
import threading
import time

from .chat import EFFORTS
from .server import UnixHTTPConnection

MAX_PARALLEL = 4          # llama-server's default slot count
MAX_RESULT = 8000         # per tool result inside an agent
REPORT_LIMIT = 6000       # what an agent hands back
SYSTEM = ("You are a subagent: a helper working on one task for the main assistant, who will read "
          "your final answer. Work independently: use your tools to look things up when the task "
          "needs it, without asking questions. Then reply with a concise report of what you found "
          "or produced, with the specific details (names, paths, numbers, quotes) the main "
          "assistant needs. No preamble.")

DELEGATE_SPEC = {"type": "function", "function": {
    "name": "delegate",
    "description": "Hand off one or more independent subtasks to helper agents. They run in parallel, "
                   "each in a fresh context with read-only tools (read files, list folders, search), "
                   "and each returns a short report. Use it for work that needs a lot of reading, or "
                   "several separate investigations; not for simple questions. Write each task so it "
                   "makes sense on its own, with every path and detail it needs.",
    "parameters": {"type": "object", "properties": {
        "tasks": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_PARALLEL,
                  "description": "self-contained task descriptions"}},
        "required": ["tasks"]}}}


class Agent:
    def __init__(self, num, task, manager, background):
        self.num, self.task, self.m, self.background = num, task, manager, background
        self.status = "running"          # running | done | failed | stopped
        self.report = ""
        self.started = time.time()
        self.ended = None
        self.tokens = 0
        self.tool_calls = 0
        self.activity = "starting"
        self.seen = False                # has the user been told it finished?
        self._stop = threading.Event()
        self._conn = None
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"agent-{num}")

    @property
    def secs(self):
        return (self.ended or time.time()) - self.started

    def stop(self):
        self._stop.set()
        conn = self._conn
        if conn:
            try:
                conn.close()  # stops generation on the server
            except OSError:
                pass

    # ------------------------------------------------------------------ the loop
    def _run(self):
        try:
            self.report = self._work()
            self.status = "stopped" if self._stop.is_set() else "done"
        except Exception as e:
            if self._stop.is_set():
                self.status = "stopped"
            else:
                self.status, self.report = "failed", f"{type(e).__name__}: {e}"
        finally:
            self.ended = time.time()
            self.m._finished(self)

    def _work(self):
        tools = self.m.tools()
        specs = [{"type": "function", "function": {
            "name": t.qname, "description": t.description or t.name, "parameters": t.schema}}
            for t in tools.values()]
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": self.task}]
        for _ in range(self.m.max_rounds):
            if self._stop.is_set():
                return ""
            self.activity = "thinking"
            msg = self._complete(messages, specs)
            calls = msg.get("tool_calls") or []
            if not calls:
                text = (msg.get("content") or "").strip()
                return text[:REPORT_LIMIT] + ("\n…[report truncated]" if len(text) > REPORT_LIMIT else "")
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for call in calls:
                if self._stop.is_set():
                    return ""
                fn = call.get("function") or {}
                self.tool_calls += 1
                self.activity = f"{fn.get('name', '?').split('__')[-1]}"
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": self._call_tool(tools, fn.get("name"), fn.get("arguments"))})
        # out of rounds: ask for a report with what it has
        messages.append({"role": "user", "content": "Stop using tools now and write your report."})
        return (self._complete(messages, []).get("content") or "").strip()[:REPORT_LIMIT]

    def _complete(self, messages, specs):
        srv = self.m.server()
        think, budget = EFFORTS[self.m.effort]
        body = {"messages": messages, "stream": False, "chat_template_kwargs": {"enable_thinking": think}}
        if think and budget > 0:
            body["thinking_budget_tokens"] = budget
        if specs:
            body["tools"] = specs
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
        if len(result) > MAX_RESULT:
            result = result[:MAX_RESULT] + f"\n…[truncated, {len(result) - MAX_RESULT} more chars]"
        return result


class Agents:
    """Starts, tracks and reports on subagents for one q session."""

    def __init__(self, server_getter, toolbox, effort="medium", max_rounds=12):
        self.server, self.toolbox = server_getter, toolbox
        self.effort, self.max_rounds = effort, max_rounds
        self.all = []
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(MAX_PARALLEL)
        self._changed = threading.Condition(self._lock)

    def tools(self):
        """Only tools that never need approval."""
        if not self.toolbox.enabled:
            return {}
        return {q: t for q, t in self.toolbox.index.items() if t.auto or q in self.toolbox.always}

    def start(self, task, background=True):
        with self._lock:
            a = Agent(len(self.all) + 1, task, self, background)
            self.all.append(a)

        def go():
            with self._slots:
                if not a._stop.is_set():
                    a.started = time.time()
                    a._run()
                else:
                    a.status, a.ended = "stopped", time.time()
                    self._finished(a)
        a.thread = threading.Thread(target=go, daemon=True, name=f"agent-{a.num}")
        a.thread.start()
        return a

    def _finished(self, agent):
        with self._changed:
            self._changed.notify_all()

    def running(self):
        return [a for a in self.all if a.status == "running"]

    def get(self, num):
        return self.all[num - 1] if 0 < num <= len(self.all) else None

    def stop_all(self):
        for a in self.running():
            a.stop()

    def take_finished(self):
        """Background agents that finished since we last told the user."""
        out = [a for a in self.all if a.background and a.status != "running" and not a.seen]
        for a in out:
            a.seen = True
        return out

    def run_batch(self, tasks, progress=None):
        """For the delegate tool: run tasks in parallel, wait for all, return their reports."""
        batch = [self.start(t, background=False) for t in tasks]
        try:
            with self._changed:
                while any(a.status == "running" for a in batch):
                    if progress:
                        progress(batch)
                    self._changed.wait(0.5)
        except KeyboardInterrupt:
            for a in batch:
                a.stop()
            raise
        for a in batch:
            a.seen = True
        return batch


def report_text(agents):
    """How finished agents' reports are given to the model."""
    parts = []
    for a in agents:
        head = f"[helper agent {a.num} — {a.status}, {a.secs:.0f}s, {a.tool_calls} tool calls]\nTask: {a.task}"
        body = a.report or "(no report)"
        parts.append(f"{head}\nReport:\n{body}")
    return "\n\n".join(parts)
