"""Everything the model can call: load_skill, plus the tools of each MCP server.

MCP tools ask before running unless listed in that server's autoApprove, or you
answered [a]lways this session. load_skill only reads skill files, so it never asks.
"""
import json

from . import skills as skills_mod
from . import ui

MAX_RESULT = 12000


class Toolbox:
    def __init__(self, skills, mcps):
        self.skills = skills
        self.mcps = mcps
        self.index = {t.qname: t for s in mcps for t in s.tools}
        self.always = set()
        self.enabled = True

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
            out.append({"type": "function", "function": {
                "name": t.qname, "description": t.description or t.name,
                "parameters": t.schema}})
        return out

    def system_addendum(self):
        if not (self.enabled and self.skills):
            return ""
        lines = "\n".join(f"- {s.name}: {s.description}" for s in self.skills.values())
        return ("You have skills: packaged instructions for particular tasks. When a request "
                "matches one, call load_skill with its name first and follow it.\n"
                f"Available skills:\n{lines}")

    def call(self, name, raw_args):
        try:
            args = json.loads(raw_args or "{}")
        except json.JSONDecodeError:
            return "error: the tool arguments were not valid JSON"
        if name == "load_skill":
            skill = self.skills.get(args.get("name", ""))
            if not skill:
                return f"error: no skill named {args.get('name')!r}"
            ui.note(f"  ◆ skill: {skill.name}" + (f" / {args['file']}" if args.get("file") else ""))
            return skills_mod.load(skill, args.get("file"))
        tool = self.index.get(name)
        if not tool:
            return f"error: unknown tool {name}"
        if not self._approve(tool, args):
            return "The user declined this tool call."
        ui.status(f"  ⚙ running {tool.server.name} › {tool.name}…")
        try:
            result = tool.server.call(tool.name, args)
        except Exception as e:
            result = f"error: {e}"
        ui.clear_status()
        ui.note(f"  ⚙ {tool.server.name} › {tool.name} ({len(result)} chars)")
        if len(result) > MAX_RESULT:
            result = result[:MAX_RESULT] + f"\n…[truncated, {len(result) - MAX_RESULT} more chars]"
        return result

    def _approve(self, tool, args):
        if tool.auto or tool.qname in self.always:
            return True
        preview = json.dumps(args, ensure_ascii=False)
        if len(preview) > 400:
            preview = preview[:400] + "…"
        ans = ui.ask_tty(f"{ui.WARN}  ⚙ {tool.server.name} › {tool.name}{ui.RESET} "
                         f"{ui.DIM}{preview}{ui.RESET}\n    allow? [y]es / [N]o / [a]lways this session: ")
        if ans in ("a", "always"):
            self.always.add(tool.qname)
            return True
        return ans in ("y", "yes")
