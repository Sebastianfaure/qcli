"""A conversation: streams replies, applies the effort level, runs the tool loop, keeps the
context in check, and reports time and tokens for every answer."""
import json
import sys
import time
import uuid

from . import ui
from .render import Markdown
from .server import UnixHTTPConnection

# effort -> (thinking on?, thinking budget in tokens; -1 = unlimited)
EFFORTS = {
    "low": (False, 0),
    "medium": (True, 1024),
    "high": (True, 4096),
    "max": (True, -1),
}
COMPACT_AT = 0.8      # summarize older messages when the context is this full
KEEP_RECENT = 4       # ...but keep at least this many recent messages verbatim


def human(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class Session:
    def __init__(self, server, toolbox, effort="medium", show_thinking=False, system="",
                 max_rounds=20, stats=True, markdown=True, auto_compact=True, on_turn=None):
        self.server, self.toolbox = server, toolbox
        self.effort, self.show_thinking, self.system = effort, show_thinking, system
        self.max_rounds, self.stats, self.auto_compact = max_rounds, stats, auto_compact
        self.markdown = markdown and sys.stdout.isatty() and ui.COLOR
        self.on_turn = on_turn          # called after every finished turn (history saving)
        self.history = []               # user / assistant / tool messages; system added per request
        self.n_ctx = None
        self.ctx_used = 0
        self.last_answer = ""

    def messages(self):
        system = "\n\n".join(p for p in (self.system, self.toolbox.system_addendum()) if p)
        return ([{"role": "system", "content": system}] if system else []) + self.history

    # ---------------------------------------------------------------- one turn
    def ask(self, text):
        """Run one user turn to completion. On Ctrl-C or error the whole turn is rolled back."""
        t0 = time.time()
        reload = self.server.ensure(lambda s: ui.status(f"loading model… {s:.0f}s"))
        if reload:
            ui.clear_status()
            ui.note(f"  (model reloaded in {reload:.1f}s)", ui.MUTED)
        if self.n_ctx is None:
            self.n_ctx = self.server.n_ctx()
        if self.auto_compact and self.n_ctx and self.ctx_used > COMPACT_AT * self.n_ctx:
            self.compact(auto=True)
        mark = len(self.history)
        self.history.append({"role": "user", "content": text})
        totals = {"tokens": 0, "thought": 0, "tps": 0.0, "tools": 0}
        retried = False
        try:
            for _ in range(self.max_rounds):
                try:
                    content, calls, info = self._complete()
                except ContextFull:
                    if retried or not self.compact(auto=True, keep_last_user=True):
                        raise RuntimeError("the conversation is too long for the model's context. "
                                           "Use /clear, or start q with a bigger -c")
                    retried = True
                    continue
                totals["tokens"] += info["tokens"]
                totals["thought"] += info["thought"]
                totals["tps"] = info["tps"] or totals["tps"]
                msg = {"role": "assistant", "content": content}
                if calls:
                    msg["tool_calls"] = calls
                self.history.append(msg)
                if not calls:
                    self.last_answer = content
                    break
                for call in calls:
                    totals["tools"] += 1
                    result = self.toolbox.call(call["function"]["name"], call["function"]["arguments"])
                    self.history.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            else:
                ui.note(f"(stopped after {self.max_rounds} tool rounds)")
        except KeyboardInterrupt:
            del self.history[mark:]
            ui.clear_status()
            sys.stdout.write(ui.RESET + "\n")
            ui.note("(interrupted)")
            return None
        except Exception:
            del self.history[mark:]
            raise
        if self.stats:
            self._stats(time.time() - t0, totals)
        if self.on_turn:
            self.on_turn()
        return self.last_answer

    def _stats(self, secs, t):
        parts = [f"⏱ {secs:.1f}s", f"{t['tokens']} tokens"]
        if t["thought"]:
            parts.append(f"thought {t['thought']}")
        if t["tps"]:
            parts.append(f"{t['tps']:.1f} tok/s")
        if t["tools"]:
            parts.append(f"{t['tools']} tool call{'s' if t['tools'] != 1 else ''}")
        if self.n_ctx:
            pct = 100 * self.ctx_used / self.n_ctx
            color = ui.WARN if pct > 70 else ui.MUTED
            parts.append(f"{color}context {human(self.ctx_used)}/{human(self.n_ctx)} ({pct:.0f}%){ui.MUTED}")
        parts.append(f"effort {self.effort}")
        ui.write(f"\n{ui.MUTED}  {' · '.join(parts)}{ui.RESET}\n")

    # ---------------------------------------------------------------- requests
    def _body(self, messages, stream=True, tools=True, effort=None):
        think, budget = EFFORTS[effort or self.effort]
        body = {"messages": messages, "stream": stream,
                "chat_template_kwargs": {"enable_thinking": think}}
        if stream:
            body["stream_options"] = {"include_usage": True}
        if think and budget > 0:
            body["thinking_budget_tokens"] = budget
        specs = self.toolbox.specs() if tools else []
        if specs:
            body["tools"] = specs
        return body

    def _post(self, body):
        conn = UnixHTTPConnection(self.server.sock)
        conn.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200:
            detail = r.read().decode(errors="replace")
            conn.close()
            try:
                detail = json.loads(detail)["error"]["message"]
            except Exception:
                pass
            if r.status == 400 and ("context" in detail.lower() or "exceed" in detail.lower()):
                raise ContextFull(detail)
            raise RuntimeError(f"model error ({r.status}): {detail[:400]}")
        return conn, r

    def _complete(self):
        spin = ui.Spinner()
        spin.start("reading…")
        try:
            conn, r = self._post(self._body(self.messages()))
            try:
                return self._read_stream(r, spin)
            finally:
                conn.close()  # on Ctrl-C this also stops generation on the server
        finally:
            spin.stop()

    def _read_stream(self, r, spin):
        out = sys.stdout
        md = Markdown(out.write, color=self.markdown, width=min(ui.width(), 100)) if self.markdown else None
        content, calls, timings, usage = [], {}, None, None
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
            usage = chunk.get("usage") or usage
            self.server.touch()
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}

            if delta.get("reasoning_content"):
                thought += 1
                if self.show_thinking:
                    if mode != "think":
                        spin.stop()
                        ui.write(f"{ui.THINK}{ui.BOLD}✻ thinking{ui.RESET}\n{ui.THINK}{ui.ITALIC}")
                        mode = "think"
                    ui.write(delta["reasoning_content"])
                else:
                    spin.update(f"thinking… {thought} tokens")

            if delta.get("content"):
                if mode == "think":
                    ui.write(f"{ui.RESET}\n\n")
                spin.stop()
                mode = "text"
                if md:
                    md.feed(delta["content"])
                else:
                    out.write(delta["content"])
                out.flush()
                content.append(delta["content"])

            for tc in delta.get("tool_calls") or []:
                if mode == "think":
                    ui.write(f"{ui.RESET}\n")
                    mode = None
                spin.update("preparing a tool call…")
                slot = calls.setdefault(tc.get("index", 0), {
                    "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""

        if md:
            md.finish()
        if mode == "think":
            ui.write(ui.RESET + "\n")
        text = "".join(content)
        if text and not text.endswith("\n"):
            out.write("\n")
        out.flush()

        if usage:
            self.ctx_used = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
        tool_calls = []
        for slot in calls.values():
            slot["id"] = slot["id"] or uuid.uuid4().hex[:24]
            tool_calls.append(slot)
        info = {"tokens": (usage or {}).get("completion_tokens") or (timings or {}).get("predicted_n", 0),
                "thought": thought, "tps": (timings or {}).get("predicted_per_second", 0.0)}
        return text, tool_calls, info

    # ---------------------------------------------------------------- context
    def compact(self, auto=False, keep_last_user=False):
        """Replace older messages with a summary written by the model. Returns True if it did."""
        cut = self._cut_point(keep_last_user)
        if cut <= 0:
            if not auto:
                ui.note("nothing to compact yet")
            return False
        old, recent = self.history[:cut], self.history[cut:]
        transcript = "\n\n".join(_as_text(m) for m in old)
        spin = ui.Spinner()
        spin.start("summarizing older messages to free up context…", ui.MUTED)
        try:
            conn, r = self._post(self._body([
                {"role": "system", "content": "You write compact notes of a conversation so it can "
                 "continue without the full text. Keep every fact, decision, name, number, file path, "
                 "code snippet that matters, and open question. Use short bullet points."},
                {"role": "user", "content": f"Conversation so far:\n\n{transcript}\n\nWrite the notes."}],
                stream=False, tools=False, effort="low"))
            summary = json.loads(r.read())["choices"][0]["message"]["content"]
            conn.close()
        finally:
            spin.stop()
        self.history = [{"role": "user", "content": f"(Notes from earlier in our conversation)\n{summary}"},
                        {"role": "assistant", "content": "Understood, I have the earlier context."}] + recent
        self.ctx_used = 0
        ui.note(f"  ↻ summarized {len(old)} older messages to free up context", ui.MUTED)
        return True

    def _cut_point(self, keep_last_user):
        """Where to cut: the latest user message that still leaves KEEP_RECENT messages after it
        (never after the current turn's own message). 0 means there is nothing to summarize."""
        users = [i for i, m in enumerate(self.history) if m["role"] == "user" and i > 0]
        limit = len(self.history) - KEEP_RECENT
        if keep_last_user and users:
            limit = min(max(limit, 0), users[-1]) if limit > 0 else users[-1]
        ok = [i for i in users if i <= limit]
        return ok[-1] if ok else 0


class ContextFull(RuntimeError):
    pass


def _as_text(m):
    if m["role"] == "tool":
        return f"[tool result]\n{str(m.get('content', ''))[:2000]}"
    if m.get("tool_calls"):
        calls = ", ".join(c["function"]["name"] for c in m["tool_calls"])
        return f"assistant: {m.get('content') or ''}\n[called tools: {calls}]"
    return f"{m['role']}: {m.get('content') or ''}"
