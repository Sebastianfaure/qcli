"""A conversation: streams replies, applies the effort level, and runs the tool loop."""
import json
import sys
import uuid

from . import ui
from .server import UnixHTTPConnection

# effort -> (thinking on?, thinking budget in tokens; -1 = unlimited)
EFFORTS = {
    "low": (False, 0),
    "medium": (True, 1024),
    "high": (True, 4096),
    "max": (True, -1),
}


class Session:
    def __init__(self, server, toolbox, effort="medium", show_thinking=False, system="",
                 max_rounds=20, stats=True):
        self.server, self.toolbox = server, toolbox
        self.effort, self.show_thinking, self.system = effort, show_thinking, system
        self.max_rounds, self.stats = max_rounds, stats
        self.history = []  # user / assistant / tool messages; the system prompt is added per request

    def messages(self):
        system = "\n\n".join(p for p in (self.system, self.toolbox.system_addendum()) if p)
        return ([{"role": "system", "content": system}] if system else []) + self.history

    def ask(self, text):
        """Run one user turn to completion. On Ctrl-C or error the whole turn is rolled back."""
        mark = len(self.history)
        self.history.append({"role": "user", "content": text})
        try:
            for _ in range(self.max_rounds):
                content, calls = self._complete()
                msg = {"role": "assistant", "content": content}
                if calls:
                    msg["tool_calls"] = calls
                self.history.append(msg)
                if not calls:
                    return content
                for call in calls:
                    result = self.toolbox.call(call["function"]["name"], call["function"]["arguments"])
                    self.history.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            ui.note(f"(stopped after {self.max_rounds} tool rounds)")
        except KeyboardInterrupt:
            del self.history[mark:]
            ui.clear_status()
            sys.stdout.write("\n")
            ui.note("(interrupted)")
        except Exception:
            del self.history[mark:]
            raise

    def _complete(self):
        think, budget = EFFORTS[self.effort]
        body = {"messages": self.messages(), "stream": True,
                "chat_template_kwargs": {"enable_thinking": think}}
        if think and budget > 0:
            body["thinking_budget_tokens"] = budget
        tools = self.toolbox.specs()
        if tools:
            body["tools"] = tools

        conn = UnixHTTPConnection(self.server.sock)
        try:
            conn.request("POST", "/v1/chat/completions", json.dumps(body),
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            if r.status != 200:
                detail = r.read().decode(errors="replace")
                try:
                    detail = json.loads(detail)["error"]["message"]
                except Exception:
                    pass
                raise RuntimeError(f"model error ({r.status}): {detail[:400]}")
            return self._read_stream(r)
        finally:
            conn.close()  # on Ctrl-C this also stops generation on the server

    def _read_stream(self, r):
        content, calls, timings = [], {}, None
        thought, mode = 0, None  # mode: None | "think" | "text"
        for raw in r:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            timings = chunk.get("timings") or timings
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}

            if delta.get("reasoning_content"):
                thought += 1
                if self.show_thinking:
                    if mode != "think":
                        sys.stderr.write(f"{ui.DIM}{ui.ITALIC}")
                        mode = "think"
                    sys.stderr.write(delta["reasoning_content"])
                    sys.stderr.flush()
                else:
                    ui.status(f"thinking… {thought} tokens")

            if delta.get("content"):
                if mode == "think":
                    sys.stderr.write(f"{ui.RESET}\n\n")
                elif thought:
                    ui.clear_status()
                mode = "text"
                sys.stdout.write(delta["content"])
                sys.stdout.flush()
                content.append(delta["content"])

            for tc in delta.get("tool_calls") or []:
                if mode == "think":
                    sys.stderr.write(f"{ui.RESET}\n")
                    mode = None
                slot = calls.setdefault(tc.get("index", 0), {
                    "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""

        if mode == "think":
            sys.stderr.write(ui.RESET + "\n")
        else:
            ui.clear_status()
        text = "".join(content)
        if text and not text.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()

        tool_calls = []
        for slot in calls.values():
            slot["id"] = slot["id"] or uuid.uuid4().hex[:24]
            tool_calls.append(slot)
        if self.stats and timings and (text or not tool_calls):
            n, tps = timings.get("predicted_n", 0), timings.get("predicted_per_second", 0)
            extra = f" · thought {thought}" if thought else ""
            ui.note(f"  {n} tokens · {tps:.1f} tok/s{extra} · effort {self.effort}")
        return text, tool_calls
