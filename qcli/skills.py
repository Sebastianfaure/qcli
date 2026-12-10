"""Skills: folders with a SKILL.md (frontmatter name + description, then instructions).

Looked up in <repo>/skills (synced via git) and ~/.config/qcli/skills (private to this
device); a private skill with the same name wins. The model sees only names and
descriptions until it loads one with the load_skill tool, or you force one with /skill.
"""
from pathlib import Path

from .config import CONFIG, REPO


class Skill:
    def __init__(self, name, description, path):
        self.name, self.description, self.dir = name, description, Path(path)


def parse(text):
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip().strip("\"'")
            body = text[end + 4:].lstrip("\n")
    return meta, body


def discover():
    found = {}
    for base in (REPO / "skills", CONFIG / "skills"):
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            f = d / "SKILL.md"
            if f.is_file():
                meta, _ = parse(f.read_text(errors="replace"))
                name = meta.get("name") or d.name
                found[name] = Skill(name, meta.get("description", ""), d)
    return found


def load(skill, file=None):
    root = skill.dir.resolve()
    if file:
        p = (root / file).resolve()
        if not p.is_relative_to(root) or not p.is_file():
            return f"error: no file '{file}' in skill '{skill.name}'"
        return p.read_text(errors="replace")[:20000]
    _, body = parse((root / "SKILL.md").read_text(errors="replace"))
    extras = sorted(str(p.relative_to(root)) for p in root.rglob("*")
                    if p.is_file() and p.name != "SKILL.md")[:50]
    out = f"# Skill: {skill.name}\n\n{body}"
    if extras:
        out += ("\n\nOther files in this skill (read with load_skill and file=...):\n"
                + "\n".join(f"- {e}" for e in extras))
    return out
