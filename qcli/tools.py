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
        self.agents = None  # set by main: lets the model delegate to helper agents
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
        if self.agents is not None:
            from .agents import DELEGATE_SPEC
            out.append(DELEGATE_SPEC)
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
        if self.agents is not None:
            parts.append("For big jobs that need a lot of reading or several separate investigations "
                         "(for example reviewing a folder of files, or comparing several projects), call "
                         "delegate with the goal: helper agents split it up and work in parallel, and you "
                         "get their reports to answer from. Answer only from what the reports say. "
                         "They only read. Don't delegate simple questions.")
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
        if name == "delegate" and self.agents is not None:
            return self._delegate(args)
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

    def _delegate(self, args):
        from .agents import MAX_PARALLEL, report_text
        goal = str(args.get("goal") or "").strip()
        tasks = []  # always plan: models split better after looking around than up front
        if not goal and not tasks:
            return "error: give delegate a goal"
        spin = ui.Spinner()
        shown = {"plan": False}

        def show_plan(lead):
            from .agents import waves
            plan = lead.plan
            spin.stop()
            if not plan["split"]:
                ui.note(f"  ⧉ lead: one agent will do it{(' (' + plan['reason'] + ')') if plan['reason'] else ''}",
                        ui.ACCENT)
            else:
                w = waves(plan["parts"])
                rounds = max(w) + 1
                ui.note(f"  ⧉ plan: {len(plan['parts'])} parts"
                        + (f" in {rounds} waves" if rounds > 1 else ", all in parallel"), ui.ACCENT)
                for i, part in enumerate(plan["parts"]):
                    t = part["task"] if len(part["task"]) <= 70 else part["task"][:67] + "…"
                    after = f" {ui.MUTED}(after {', '.join(str(d + 1) for d in part['depends_on'])}){ui.RESET}" \
                        if part["depends_on"] else ""
                    ui.note(f"    {i + 1}. {t}{after}", ui.ACCENT)
            spin.start("agents working…", ui.ACCENT)

        def progress(batch):
            lead = batch[0] if batch[0].kind == "lead" else None
            if lead and lead.plan and not shown["plan"]:
                shown["plan"] = True
                show_plan(lead)
            if lead and not lead.children:
                spin.update(f"lead: {lead.activity}… {lead.secs:.0f}s")
                return
            group = lead.children if lead else batch
            done = sum(1 for a in group if not a.live)
            acts = ", ".join(sorted({a.activity for a in group if a.live})) or "finishing"
            spin.update(f"{done}/{len(group)} parts done · {acts} · {max(a.secs for a in [*batch, *group]):.0f}s")

        if tasks:
            for t in tasks:
                ui.note(f"  ⧉ agent: {t if len(t) <= 70 else t[:67] + '…'}", ui.ACCENT)
        spin.start("lead: looking around…" if not tasks else f"{len(tasks)} agents working…", ui.ACCENT)
        try:
            if tasks:
                group = self.agents.run_batch(tasks, progress)
                result = report_text(group, goal=goal or None)
            else:
                lead = self.agents.run_lead(goal, progress)
                group = lead.children or [lead]
                result = lead.report if lead.status == "done" else f"error: the agents {lead.status}: {lead.report}"
        finally:
            spin.stop()
        for a in group:
            mark = "✓" if a.status == "done" else "✗"
            ui.note(f"  {mark} agent {a.num} {a.status} {ui.MUTED}({a.secs:.0f}s, {a.tokens} tokens, "
                    f"{a.tool_calls} tool calls){ui.RESET}", ui.ACCENT if a.status == "done" else ui.ERR)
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
