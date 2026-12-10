"""The interactive chat. Line editing and history live in memory only - nothing is written."""
import json
import os
import readline

from . import skills as skills_mod
from . import ui
from .chat import EFFORTS

COMMANDS = {
    "/help": "show this help",
    "/effort": "[low|medium|high|max]  how hard the model thinks",
    "/think": "toggle showing the model's reasoning",
    "/model": "[name]  switch model, keeping the conversation",
    "/system": "[text]  show or set the system prompt",
    "/skills": "list skills",
    "/skill": "NAME [message]  use a skill for your next message",
    "/mcp": "list MCP servers and their tools",
    "/tools": "[on|off]  let the model use skills and MCP tools",
    "/retry": "regenerate the last answer",
    "/clear": "forget the conversation",
    "/save": "FILE  save the conversation (JSON, only you can read it)",
    "/load": "FILE  load a saved conversation",
    "/exit": "quit (or Ctrl-D, or Ctrl-C twice)",
}


class Repl:
    def __init__(self, app):
        self.app = app
        self.pending_skill = None
        readline.set_auto_history(True)
        readline.set_completer_delims(" \t\n")
        readline.set_completer(self._complete)
        if "libedit" in (readline.__doc__ or ""):
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")

    @property
    def s(self):
        return self.app.session

    def _complete(self, text, state):
        buf = readline.get_line_buffer()
        if " " not in buf:
            opts = [c for c in COMMANDS if c.startswith(text)]
        else:
            cmd = buf.split(" ", 1)[0]
            pool = {"/effort": EFFORTS, "/model": self.app.models, "/skill": self.app.toolbox.skills,
                    "/tools": ["on", "off"]}.get(cmd, [])
            opts = [o + " " for o in sorted(pool) if o.startswith(text)]
        return opts[state] if state < len(opts) else None

    def prompt(self):
        tag = f"{self.app.key}·{self.s.effort}"
        if ui.COLOR:
            return (f"\001{ui.DIM}\002{tag} \001{ui.RESET}{ui.ACCENT}{ui.BOLD}\002q›\001{ui.RESET}\002 ")
        return f"{tag} q› "

    def read(self):
        line = input(self.prompt())
        if line.strip() == '"""':  # multi-line block until a closing """
            lines = []
            while True:
                nxt = input("… ")
                if nxt.strip() == '"""':
                    return "\n".join(lines)
                lines.append(nxt)
        return line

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
            if line.startswith("/"):
                cmd, _, arg = line.partition(" ")
                if cmd in ("/exit", "/quit"):
                    return
                try:
                    self.command(cmd, arg.strip())
                except Exception as e:
                    ui.err(str(e))
                continue
            self.send(line)

    def send(self, text):
        if self.pending_skill:
            skill = self.pending_skill
            self.pending_skill = None
            ui.note(f"  ◆ skill: {skill.name}")
            text = (f"Follow this skill for my request.\n\n{skills_mod.load(skill)}\n\n"
                    f"---\n\nMy request: {text}")
        try:
            self.s.ask(text)
        except Exception as e:
            ui.err(str(e))

    def command(self, cmd, arg):
        s = self.s
        if cmd == "/help":
            width = max(len(c) for c in COMMANDS)
            for c, h in COMMANDS.items():
                print(f"  {ui.ACCENT}{c.ljust(width)}{ui.RESET}  {h}")
            print(f"  {ui.DIM}type \"\"\" on its own line to start and end a multi-line message{ui.RESET}")
        elif cmd == "/effort":
            if arg:
                if arg not in EFFORTS:
                    raise ValueError(f"effort must be one of: {', '.join(EFFORTS)}")
                s.effort = arg
            think, budget = EFFORTS[s.effort]
            desc = "no thinking" if not think else ("unlimited thinking" if budget < 0
                                                     else f"thinks up to {budget} tokens")
            ui.note(f"effort: {s.effort} ({desc})")
        elif cmd == "/think":
            s.show_thinking = not s.show_thinking
            ui.note(f"show reasoning: {'on' if s.show_thinking else 'off'}")
        elif cmd == "/model":
            if not arg:
                for k, m in sorted(self.app.models.items()):
                    mark = "●" if k == self.app.key else " "
                    print(f"  {mark} {k:8} {m['name']}")
                return
            self.app.switch_model(arg)
        elif cmd == "/system":
            if arg:
                s.system = arg
            ui.note(f"system prompt: {s.system or '(none)'}")
        elif cmd == "/skills":
            if not self.app.toolbox.skills:
                ui.note("no skills. Add folders with a SKILL.md to ~/.config/qcli/skills/")
            for sk in self.app.toolbox.skills.values():
                print(f"  {ui.ACCENT}{sk.name}{ui.RESET}  {sk.description}")
        elif cmd == "/skill":
            name, _, rest = arg.partition(" ")
            skill = self.app.toolbox.skills.get(name)
            if not skill:
                raise ValueError(f"no skill '{name}' (see /skills)")
            self.pending_skill = skill
            if rest.strip():
                self.send(rest.strip())
            else:
                ui.note(f"skill '{name}' will be used for your next message")
        elif cmd == "/mcp":
            if not self.app.toolbox.mcps:
                ui.note("no MCP servers. Configure them in ~/.config/qcli/mcp.json")
            for srv in self.app.toolbox.mcps:
                print(f"  {ui.ACCENT}{srv.name}{ui.RESET}  ({len(srv.tools)} tools)")
                for t in srv.tools:
                    flag = f" {ui.GOOD}auto{ui.RESET}" if t.auto or t.qname in self.app.toolbox.always else ""
                    print(f"    {t.name}{flag}  {ui.DIM}{t.description[:70]}{ui.RESET}")
        elif cmd == "/tools":
            if arg in ("on", "off"):
                self.app.toolbox.enabled = arg == "on"
            ui.note(f"tools: {'on' if self.app.toolbox.enabled else 'off'}")
        elif cmd == "/retry":
            idx = max((i for i, m in enumerate(s.history) if m["role"] == "user"), default=None)
            if idx is None:
                raise ValueError("nothing to retry")
            text = s.history[idx]["content"]
            del s.history[idx:]
            self.send(text)
        elif cmd == "/clear":
            s.history.clear()
            ui.note("(conversation cleared)")
        elif cmd == "/save":
            if not arg:
                raise ValueError("usage: /save FILE")
            path = os.path.expanduser(arg)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"model": self.app.key, "effort": s.effort, "system": s.system,
                           "messages": s.history}, f, indent=2, ensure_ascii=False)
            ui.note(f"saved to {path}")
        elif cmd == "/load":
            if not arg:
                raise ValueError("usage: /load FILE")
            with open(os.path.expanduser(arg)) as f:
                data = json.load(f)
            if isinstance(data, list):
                data = {"messages": [m for m in data if m.get("role") != "system"]}
            s.history = data.get("messages", [])
            s.system = data.get("system", s.system)
            s.effort = data.get("effort", s.effort)
            ui.note(f"loaded {len(s.history)} messages")
        else:
            raise ValueError(f"unknown command {cmd} (see /help)")
