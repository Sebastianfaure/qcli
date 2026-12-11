"""The interactive chat. Line editing and input history live in memory only."""
import json
import os
import readline
import sys

from . import attach, skills as skills_mod, ui
from .chat import EFFORTS, human

COMMANDS = {
    "/help": "show this help",
    "/effort": "[low|medium|high|max]  how hard the model thinks",
    "/think": "toggle showing the model's reasoning",
    "/voice": "dictate a message (or press Ctrl-Space); Enter stops recording",
    "/model": "[name]  switch model, keeping the conversation",
    "/profile": "[name]  switch profile (system prompt, effort, model, skills)",
    "/system": "[text]  show or set the system prompt",
    "/skills": "list skills",
    "/skill": "NAME [message]  use a skill for your next message",
    "/agent": "GOAL  agents plan, split and do it in the background; keep chatting",
    "/agents": "[N | stop N | stop all]  list helper agents, read a report, or stop them",
    "/mcp": "list MCP servers and their tools",
    "/tools": "[on|off]  list tools, or let the model use them or not",
    "/copy": "copy the last answer to the clipboard",
    "/retry": "regenerate the last answer",
    "/compact": "summarize older messages to free up context",
    "/clear": "forget the conversation",
    "/history": "[on|off]  encrypted history for this chat",
    "/save": "FILE  save the conversation (JSON, only you can read it)",
    "/load": "FILE  load a saved conversation",
    "/exit": "quit (or Ctrl-D, or Ctrl-C twice)",
}


class Repl:
    def __init__(self, app):
        self.app = app
        self.pending_skill = None
        self.pending_files = list(app.args.file or [])
        self._typed = []  # (visible prompt length, text) of the lines just entered
        self.prefill = ""
        self.reports = []  # finished background agents whose reports go with your next message  # text to put in the next prompt (dictation lands here for editing)
        readline.set_auto_history(True)
        readline.set_completer_delims(" \t\n")
        readline.set_completer(self._complete)
        self.libedit = "libedit" in (readline.__doc__ or "")
        if self.libedit:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
            # Ctrl-Space: dictate; whatever is already typed is kept in front of the dictation
            readline.parse_and_bind(r'"\C-@": "\C-a/v \n"')

    @property
    def s(self):
        return self.app.session

    # ---------------------------------------------------------------- input
    def _complete(self, text, state):
        buf = readline.get_line_buffer()
        if text.startswith("@"):
            opts = ["@" + p for p in attach.complete_path(text[1:])]
        elif " " not in buf:
            opts = [c + " " for c in COMMANDS if c.startswith(text)]
        else:
            cmd = buf.split(" ", 1)[0]
            pool = {"/effort": EFFORTS, "/model": self.app.models, "/skill": self.app.toolbox.skills,
                    "/profile": self.app.profiles, "/tools": ["on", "off"],
                    "/history": ["on", "off"]}.get(cmd, [])
            opts = [o + " " for o in sorted(pool) if o.startswith(text)]
        return opts[state] if state < len(opts) else None

    def _prompt_text(self):
        ctx = ""
        if self.s.n_ctx and self.s.ctx_used:
            ctx = f" {human(self.s.ctx_used)}/{human(self.s.n_ctx)}"
        prof = f"{self.app.profile}·" if self.app.profile else ""
        busy = len(self.app.agents.running()) if self.app.agents else 0
        agents = f" ⧉{busy}" if busy else ""
        return f"{prof}{self.app.key}·{self.s.effort}{ctx}{agents}"

    def prompt(self):
        tag = self._prompt_text()
        visible = f"{tag} q› "
        if ui.COLOR:
            return len(visible), (f"\001{ui.MUTED}\002{tag} \001{ui.RESET}{ui.ACCENT}{ui.BOLD}\002q›"
                                  f"\001{ui.RESET}\002 ")
        return len(visible), visible

    def _agent_notices(self):
        if not self.app.agents:
            return
        for a in self.app.agents.take_finished():
            self.reports.append(a)
            first = (a.report or "").strip().splitlines()[0] if (a.report or "").strip() else "(no report)"
            first = first.replace("**", "").replace("`", "").lstrip("#> ").strip()
            first = first if len(first) <= 90 else first[:87] + "…"
            color = ui.ACCENT if a.status == "done" else ui.ERR
            ui.note(f"⧉ agent {a.num} {a.status} in {a.secs:.0f}s: {ui.RESET}{first}", color)
            ui.note(f"  {ui.MUTED}full report: /agents {a.num} · it goes with your next message{ui.RESET}")

    def read(self):
        self._agent_notices()
        n, p = self.prompt()
        text, self.prefill = self.prefill, ""
        if text and self.libedit:
            # libedit (macOS, some standalone Pythons) can't pre-fill the line: show the
            # dictation instead; Enter sends it, anything typed is added after it
            print(f"{ui.MUTED}🎤 {text}{ui.RESET}\n{ui.MUTED}   Enter to send · type to add more{ui.RESET}")
        elif text:
            def put_text():
                readline.insert_text(text)
                readline.redisplay()
            readline.set_pre_input_hook(put_text)
        try:
            line = input(p)
        finally:
            if text and not self.libedit:
                readline.set_pre_input_hook(None)
        if text and self.libedit:
            line = f"{text} {line}".strip()
        self._typed = [(n, line)]
        if line.strip() == '"""':  # multi-line block until a closing """
            lines = []
            while True:
                nxt = input("… ")
                self._typed.append((2, nxt))
                if nxt.strip() == '"""':
                    return "\n".join(lines)
                lines.append(nxt)
        return line

    def _echo_user(self, text):
        """Replace the raw input lines with a highlighted block of the message."""
        if not (ui.COLOR and sys.stdin.isatty()):
            return
        w = ui.width()
        rows = sum(max(1, -(-(n + len(t)) // w)) for n, t in self._typed)
        ui.write(f"\033[{rows}F\033[J")
        ui.user_block(text.splitlines())

    # ---------------------------------------------------------------- loop
    def run(self):
        armed = False  # Ctrl-C twice in a row at the prompt quits
        while True:
            try:
                line = self.read().strip()
                armed = False
            except EOFError:
                print()
                return
            except KeyboardInterrupt:
                print()
                if armed:
                    return
                armed = True
                ui.note("(press Ctrl-C again to quit)")
                continue
            if not line:
                continue
            if line.startswith("/") and not line.startswith("//"):
                cmd, _, arg = line.partition(" ")
                if cmd in ("/exit", "/quit"):
                    return
                try:
                    self.command(cmd, arg.strip())
                except Exception as e:
                    ui.err(str(e))
                continue
            self._echo_user(line)
            self.send(line)

    def send(self, text):
        text, attached, skipped = attach.expand(text, self.pending_files)
        self.pending_files = []
        for path, note in attached:
            ui.note(f"  📎 {path}" + (f" ({note})" if note else ""), ui.MUTED)
        for path, why in skipped:
            ui.note(f"  📎 {path}: {why}", ui.WARN)
        if self.pending_skill:
            skill, self.pending_skill = self.pending_skill, None
            ui.note(f"  ◆ skill: {skill.name}", ui.SKILL)
            text = (f"Follow this skill for my request.\n\n{skills_mod.load(skill)}\n\n"
                    f"---\n\nMy request: {text}")
        self._agent_notices()
        if self.reports:
            from .agents import report_text
            text = (f"(Background helper agents I started have finished; their reports are below for "
                    f"context.)\n\n{report_text(self.reports)}\n\n---\n\n{text}")
            self.reports = []
        try:
            self.s.ask(text)
        except Exception as e:
            ui.err(str(e))
        ui.separator()

    # ---------------------------------------------------------------- commands
    def command(self, cmd, arg):
        s, app = self.s, self.app
        if cmd == "/help":
            width = max(len(c) for c in COMMANDS)
            for c, h in COMMANDS.items():
                print(f"  {ui.ACCENT}{c.ljust(width)}{ui.RESET}  {h}")
            print(f"\n  {ui.DIM}@path attaches a file or folder (Tab completes it).  \"\"\" starts and "
                  f"ends a multi-line message.{ui.RESET}")
        elif cmd == "/effort":
            if arg:
                if arg not in EFFORTS:
                    raise ValueError(f"effort must be one of: {', '.join(EFFORTS)}")
                s.effort = arg
            think, budget = EFFORTS[s.effort]
            desc = "no thinking" if not think else ("unlimited thinking" if budget < 0
                                                     else f"thinks up to {budget} tokens")
            ui.note(f"effort: {s.effort} ({desc})")
        elif cmd == "/agent":
            if not app.agents:
                raise ValueError("helper agents are off (tools are off, or \"agents\": false in config.json)")
            if not arg:
                raise ValueError("usage: /agent TASK, e.g. /agent find every TODO in ~/projects/site and group them")
            a = app.agents.lead(arg)
            tools = ", ".join(sorted(t.name for t in app.agents.tools().values())) or "none"
            ui.note(f"⧉ agent {a.num} started: it plans, splits the work if that helps, and reports back. "
                    f"Keep chatting. {ui.MUTED}(tools: {tools}){ui.RESET}", ui.ACCENT)
        elif cmd == "/agents":
            self._agents_cmd(arg)
        elif cmd in ("/voice", "/v"):
            text = app.dictate()
            if text:
                self.prefill = (arg + " " + text).strip() if arg else text
            elif arg:
                self.prefill = arg
        elif cmd == "/think":
            s.show_thinking = not s.show_thinking
            ui.note(f"show reasoning: {'on' if s.show_thinking else 'off'}")
        elif cmd == "/model":
            if not arg:
                for k, m in sorted(app.models.items()):
                    mark = f"{ui.GOOD}●{ui.RESET}" if k == app.key else " "
                    print(f"  {mark} {k:8} {m['name']}")
                return
            app.switch_model(arg)
        elif cmd == "/profile":
            if not arg:
                for k, p in sorted(app.profiles.items()):
                    mark = f"{ui.GOOD}●{ui.RESET}" if k == app.profile else " "
                    print(f"  {mark} {ui.ACCENT}{k:10}{ui.RESET} {p.get('description', '')}")
                return
            app.apply_profile(arg)
        elif cmd == "/system":
            if arg:
                s.system = arg
            ui.note(f"system prompt: {s.system or '(none)'}")
        elif cmd == "/skills":
            if not app.toolbox.skills:
                ui.note("no skills. Add folders with a SKILL.md to ~/.config/qcli/skills/")
            for sk in app.toolbox.skills.values():
                print(f"  {ui.SKILL}{sk.name}{ui.RESET}  {sk.description}")
        elif cmd == "/skill":
            name, _, rest = arg.partition(" ")
            skill = app.toolbox.skills.get(name)
            if not skill:
                raise ValueError(f"no skill '{name}' (see /skills)")
            self.pending_skill = skill
            if rest.strip():
                self.send(rest.strip())
            else:
                ui.note(f"skill '{name}' will be used for your next message")
        elif cmd == "/mcp":
            if not app.toolbox.mcps:
                ui.note("no MCP servers. Configure them in ~/.config/qcli/mcp.json")
            for srv in app.toolbox.mcps:
                print(f"  {ui.ACCENT}{srv.name}{ui.RESET}  ({len(srv.tools)} tools)")
                for t in srv.tools:
                    print(f"    {t.name}{self._auto_flag(t)}  {ui.DIM}{t.description[:70]}{ui.RESET}")
        elif cmd == "/tools":
            if arg in ("on", "off"):
                app.toolbox.enabled = arg == "on"
                ui.note(f"tools: {arg}")
                return
            ui.note(f"tools: {'on' if app.toolbox.enabled else 'off'}")
            for t in app.toolbox.builtins:
                print(f"  {t.name}{self._auto_flag(t)}  {ui.DIM}{t.description}{ui.RESET}")
            if app.toolbox.mcps:
                print(f"  {ui.DIM}+ MCP tools: see /mcp{ui.RESET}")
        elif cmd == "/copy":
            if not s.last_answer:
                raise ValueError("no answer to copy yet")
            how = ui.copy(s.last_answer)
            ui.note(f"copied ({how})" if how else "couldn't find a way to reach the clipboard")
        elif cmd == "/retry":
            idx = max((i for i, m in enumerate(s.history) if m["role"] == "user"), default=None)
            if idx is None:
                raise ValueError("nothing to retry")
            text = s.history[idx]["content"]
            del s.history[idx:]
            ui.user_block(["(retry)"])
            try:
                s.ask(text)
            except Exception as e:
                ui.err(str(e))
            ui.separator()
        elif cmd == "/compact":
            s.compact()
        elif cmd == "/clear":
            s.history.clear()
            s.ctx_used = 0
            app.history.path = None  # a new chat gets a new history file
            ui.note("(conversation cleared)")
        elif cmd == "/history":
            if arg in ("on", "off"):
                app.history.enabled = arg == "on"
                if app.history.enabled:
                    app.save_history()
            ui.note(f"encrypted history: {'on' if app.history.enabled else 'off'}"
                    + ("" if app.history.enabled else "  (turn on with /history on)"))
        elif cmd == "/save":
            if not arg:
                raise ValueError("usage: /save FILE")
            path = os.path.expanduser(arg)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(app.state(), f, indent=2, ensure_ascii=False)
            ui.note(f"saved to {path}")
        elif cmd == "/load":
            if not arg:
                raise ValueError("usage: /load FILE")
            with open(os.path.expanduser(arg)) as f:
                data = json.load(f)
            if isinstance(data, list):
                data = {"messages": [m for m in data if m.get("role") != "system"]}
            app.restore(data)
            ui.note(f"loaded {len(s.history)} messages")
        else:
            raise ValueError(f"unknown command {cmd} (see /help)")

    def _agents_cmd(self, arg):
        agents = self.app.agents
        if not agents:
            raise ValueError("helper agents are off")
        self._agent_notices()
        words = arg.split()
        if words[:1] == ["stop"]:
            target = words[1] if len(words) > 1 else "all"
            todo = agents.running() if target == "all" else [agents.get(int(target))] if target.isdigit() else []
            todo = [a for a in todo if a and a.status == "running"]
            for a in todo:
                a.stop()
            ui.note(f"stopping {', '.join(str(a.num) for a in todo)}" if todo else "nothing to stop")
            return
        if words and words[0].isdigit():
            a = agents.get(int(words[0]))
            if not a:
                raise ValueError(f"no agent {words[0]}")
            ui.note(f"⧉ agent {a.num} · {a.status} · {a.secs:.0f}s · {a.tokens} tokens · {a.tool_calls} tool calls",
                    ui.ACCENT)
            ui.note(f"{ui.MUTED}task: {a.task}{ui.RESET}")
            if a.plan and a.plan["split"]:
                for c in a.children:
                    ui.note(f"  {ui.MUTED}part {c.num}: {c.status}, {c.secs:.0f}s · {c.task[:70]}{ui.RESET}")
            elif a.plan:
                ui.note(f"  {ui.MUTED}not split: {a.plan['reason'] or 'one agent did it'}{ui.RESET}")
            if a.live:
                ui.note(f"working: {a.activity}…", ui.MUTED)
            else:
                print(a.report or "(no report)")
            return
        if not agents.all:
            ui.note("no helper agents yet. Start one with /agent GOAL")
            return
        for a in agents.all:
            if a.parent:
                continue
            self._agent_line(a, "")
            for c in a.children:
                self._agent_line(c, "   └ ")

    @staticmethod
    def _agent_line(a, indent):
        room = 58 - len(indent)
        task = a.task if len(a.task) <= room else a.task[:room - 1] + "…"
        state = f"{a.activity}…" if a.live else a.status
        kind = "" if a.background or a.parent else f" {ui.MUTED}(delegated){ui.RESET}"
        ui.note(f"  {a.num:>2}  {indent}{state[:18]:<18} {a.secs:>4.0f}s  {task}{kind}")

    def _auto_flag(self, t):
        return f" {ui.GOOD}auto{ui.RESET}" if t.auto or t.qname in self.app.toolbox.always else ""
