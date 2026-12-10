"""Built-in tools: read, list and search files (auto-approved by default), and write files,
edit files and run shell commands (asked every time unless you add them to auto_approve).

Everything runs locally as your user, in the folder you started q from.
"""
import difflib
import fnmatch
import os
import re
import subprocess

from .attach import read_text

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", "dist", "build"}
MAX_OUT = 12000


class LocalServer:
    name = "local"


LOCAL = LocalServer()


class BuiltinTool:
    server = LOCAL

    def __init__(self, name, description, params, required, fn, preview=None):
        self.name = self.qname = name
        self.description = description
        self.schema = {"type": "object", "properties": params, "required": required}
        self.fn, self._preview = fn, preview
        self.auto = False

    def call(self, args):
        try:
            return self.fn(**args)
        except TypeError as e:
            return f"error: bad arguments: {e}"
        except OSError as e:
            return f"error: {e}"

    def preview(self, args):
        return self._preview(**args) if self._preview else None


def _p(path):
    return os.path.abspath(os.path.expanduser(path or "."))


def read_file(path, offset=1, limit=400):
    text, note = read_text(_p(path), max_bytes=2_000_000)
    if text is None:
        return f"error: {note}"
    lines = text.splitlines()
    start = max(1, int(offset))
    chunk = lines[start - 1:start - 1 + int(limit)]
    body = "\n".join(f"{i:>5}  {line}" for i, line in enumerate(chunk, start))
    more = len(lines) - (start - 1 + len(chunk))
    return body + (f"\n… {more} more lines (use offset={start + len(chunk)})" if more > 0 else "")


def list_dir(path="."):
    p = _p(path)
    out = []
    for name in sorted(os.listdir(p))[:500]:
        full = os.path.join(p, name)
        if os.path.isdir(full):
            out.append(name + "/")
        else:
            out.append(f"{name}  ({os.path.getsize(full)} bytes)")
    return "\n".join(out) or "(empty)"


def search_files(pattern, path=".", glob=None):
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"error: bad regex: {e}"
    root, hits = _p(path), []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if glob and not fnmatch.fnmatch(fn, glob):
                continue
            full = os.path.join(dirpath, fn)
            try:
                text, _ = read_text(full, max_bytes=1_000_000)
            except OSError:
                continue
            if text is None:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{os.path.relpath(full, root)}:{i}: {line.strip()[:200]}")
                    if len(hits) >= 100:
                        return "\n".join(hits) + "\n… (stopped at 100 matches)"
    return "\n".join(hits) or "no matches"


def write_file(path, content):
    p = _p(path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(content)
    return f"wrote {len(content)} chars to {p}"


def edit_file(path, old, new):
    p = _p(path)
    with open(p) as f:
        text = f.read()
    n = text.count(old)
    if n != 1:
        return f"error: the old text appears {n} times in {path}; it must appear exactly once"
    with open(p, "w") as f:
        f.write(text.replace(old, new, 1))
    return f"edited {p}"


def run_shell(command, timeout=120):
    try:
        r = subprocess.run(command, shell=True, capture_output=True, text=True,
                           timeout=int(timeout), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return f"error: timed out after {timeout}s"
    out = (r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr else "")).strip()
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + f"\n…[cut, {len(out) - MAX_OUT} more chars]"
    return f"exit code {r.returncode}\n{out}"


def _preview_write(path, content):
    lines = content.splitlines()
    head = "\n".join("    + " + l for l in lines[:12])
    more = f"\n    … {len(lines) - 12} more lines" if len(lines) > 12 else ""
    exists = "overwrite" if os.path.exists(_p(path)) else "create"
    return f"{exists} {path} ({len(lines)} lines)\n{head}{more}"


def _preview_edit(path, old, new):
    diff = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1)
    body = "\n".join("    " + l for l in list(diff)[2:40])
    return f"edit {path}\n{body}"


def _preview_shell(command, timeout=120):
    return f"$ {command}"


TOOLS = [
    BuiltinTool("read_file", "Read a text file, with line numbers.",
                {"path": {"type": "string"}, "offset": {"type": "integer", "description": "first line, from 1"},
                 "limit": {"type": "integer", "description": "max lines (default 400)"}},
                ["path"], read_file),
    BuiltinTool("list_dir", "List a folder.", {"path": {"type": "string"}}, [], list_dir),
    BuiltinTool("search_files", "Search file contents with a regex, recursively.",
                {"pattern": {"type": "string"}, "path": {"type": "string"},
                 "glob": {"type": "string", "description": "only file names matching, e.g. *.py"}},
                ["pattern"], search_files),
    BuiltinTool("write_file", "Create or overwrite a file with the given content.",
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"], write_file, _preview_write),
    BuiltinTool("edit_file", "Replace one exact, unique piece of text in a file.",
                {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
                ["path", "old", "new"], edit_file, _preview_edit),
    BuiltinTool("run_shell", "Run a shell command in the current folder and return its output.",
                {"command": {"type": "string"}, "timeout": {"type": "integer", "description": "seconds"}},
                ["command"], run_shell, _preview_shell),
]


def tools(auto_approve):
    for t in TOOLS:
        t.auto = t.name in auto_approve or auto_approve == "*"
    return list(TOOLS)
