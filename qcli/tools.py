"""Everything the model can call: load_skill, the built-in tools, and each MCP server's tools.

A tool runs without asking only if it is auto-approved (config auto_approve for built-ins,
autoApprove in mcp.json for MCP tools) or you answered [a]lways this session.
load_skill only reads skill files, so it never asks.
"""
import json

from . import skills as skills_mod
from . import ui

MAX_RESULT = 12000


class Toolbox:
    def __init__(self, skills, mcps, builtins=()):
        self.all_skills = skills
        self.skills = dict(skills)
        self.mcps = mcps
        self.builtins = list(builtins)
        self.index = {t.qname: t for t in self.builtins}
        self.index.update({t.qname: t for s in mcps for t in s.tools})
        self.always = set()
        self.enabled = True
        self.can_ask = ui.can_ask()  # no terminal to approve on: don't offer tools that need approval

    def limit_skills(self, names):
        """Profiles can restrict which skills are offered (None = all)."""
        self.skills = dict(self.all_skills) if names is None else \
            {n: s for n, s in self.all_skills.items() if n in names}

    def specs(self):
        if not self.enabled:
            return []
        out = []
        if self.skills:
            out.append({"type": "function", "function": {
                "name": "load_skill",
                "description": "Load a skill's full instructions before doing a task it covers. "
                               "Pass file= to read another file listed by the skill.",
                "parameters": {"type": "object", "properties": {
                    "name": {"type": "string", "enum": sorted(self.skills)},
                    "file": {"type": "string"}}, "required": ["name"]}}})
        for t in self.index.values():
            if not self.can_ask and not (t.auto or t.qname in self.always):
                continue
            out.append({"type": "function", "function": {
                "name": t.qname, "description": t.description or t.name, "parameters": t.schema}})
        return out

    def system_addendum(self):
        if not self.enabled:
            return ""
        parts = []
        if self.builtins:
            parts.append("You have tools to read, search and edit files and to run shell commands. "
                         "Most messages need no tools: answer directly. Use a tool only when the request "
                         "needs information or an action you cannot get otherwise (for example the "
                         "contents of a file, or running a program). Never use a tool just to print text.")
        if self.skills:
            lines = "\n".join(f"- {s.name}: {s.description}" for s in self.skills.values())
            parts.append("You have skills: packaged instructions for particular tasks. Only when a request "
                         "clearly asks for what a skill describes, call load_skill with its name first and "
                         f"follow it. Otherwise ignore them.\nAvailable skills:\n{lines}")
        return "\n\n".join(parts)

    def call(self, name, raw_args):
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return "error: the tool arguments were not a valid JSON object"
        if name == "load_skill":
            skill = self.skills.get(args.get("name", ""))
            if not skill:
                return f"error: no skill named {args.get('name')!r}"
            ui.note(f"  ◆ skill: {skill.name}" + (f" / {args['file']}" if args.get("file") else ""), ui.SKILL)
            return skills_mod.load(skill, args.get("file"))
        tool = self.index.get(name)
        if not tool:
            return f"error: unknown tool {name}"
        if not self._approve(tool, args):
            return "The user declined this tool call."
        label = tool.name if tool.server.name == "local" else f"{tool.server.name} › {tool.name}"
        spin = ui.Spinner()
        spin.start(f"running {label}…", ui.WARN)
        try:
            result = tool.call(args)
        except Exception as e:
            result = f"error: {e}"
        finally:
            spin.stop()
        summary = _summary(args)
        ui.note(f"  ⚙ {label}{(' ' + summary) if summary else ''} {ui.MUTED}({len(result)} chars)", ui.WARN)
        if len(result) > MAX_RESULT:
            result = result[:MAX_RESULT] + f"\n…[truncated, {len(result) - MAX_RESULT} more chars]"
        return result

    def _approve(self, tool, args):
        if tool.auto or tool.qname in self.always:
            return True
        label = tool.name if tool.server.name == "local" else f"{tool.server.name} › {tool.name}"
        preview = tool.preview(args)
        if preview is None:
            preview = json.dumps(args, ensure_ascii=False)
            if len(preview) > 400:
                preview = preview[:400] + "…"
        ans = ui.ask_tty(f"{ui.WARN}{ui.BOLD}  ⚙ {label}{ui.RESET}\n{ui.DIM}    {preview}{ui.RESET}\n"
                         f"    {ui.WARN}allow?{ui.RESET} [y]es / [N]o / [a]lways this session: ")
        if ans in ("a", "always"):
            self.always.add(tool.qname)
            return True
        return ans in ("y", "yes")


def _summary(args):
    for k in ("path", "command", "pattern", "name", "query", "url"):
        if isinstance(args.get(k), str):
            v = args[k]
            return v if len(v) <= 60 else v[:57] + "…"
    return ""
