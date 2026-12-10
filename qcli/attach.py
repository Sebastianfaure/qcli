"""Put files into a message: `q -f notes.md "..."` or `@notes.md` anywhere in a message.

`@dir/` attaches a listing of that folder. Email addresses and @mentions that aren't
paths are left alone. Binary files are skipped; large files are cut off.
"""
import os
import re

MAX_BYTES = 200_000
MAX_LIST = 300
AT = re.compile(r"(?<![\w@])@((?:~|\.{1,2})?/?[\w.\-/~+]+)")


def read_text(path, max_bytes=MAX_BYTES):
    with open(path, "rb") as f:
        data = f.read(max_bytes + 1)
    if b"\0" in data[:8192]:
        return None, "binary file, skipped"
    note = ""
    if len(data) > max_bytes:
        data = data[:max_bytes]
        note = f"cut off after {max_bytes // 1000} KB"
    return data.decode("utf-8", errors="replace"), note


def block(path):
    """A tagged block for one file or folder, or (None, reason)."""
    p = os.path.expanduser(path)
    if os.path.isdir(p):
        names = sorted(os.listdir(p))
        shown = [n + ("/" if os.path.isdir(os.path.join(p, n)) else "") for n in names[:MAX_LIST]]
        more = f"\n… and {len(names) - MAX_LIST} more" if len(names) > MAX_LIST else ""
        return f'<folder path="{path}">\n' + "\n".join(shown) + more + "\n</folder>", ""
    if os.path.isfile(p):
        text, note = read_text(p)
        if text is None:
            return None, note
        return f'<file path="{path}">\n{text}\n</file>', note
    return None, "not found"


def expand(text, extra_files=()):
    """Returns (message with attachments appended, [(path, note)] attached, [(path, why)] skipped)."""
    seen, blocks, attached, skipped = set(), [], [], []
    paths = list(extra_files)
    for m in AT.finditer(text):
        cand = m.group(1).rstrip(".,;:!?)")
        if os.path.exists(os.path.expanduser(cand)):
            paths.append(cand)
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        b, note = block(path)
        if b is None:
            skipped.append((path, note))
        else:
            blocks.append(b)
            attached.append((path, note))
    if blocks:
        text = text + "\n\n" + "\n\n".join(blocks)
    return text, attached, skipped


def complete_path(prefix):
    """Readline completion for @paths."""
    import glob
    base = os.path.expanduser(prefix)
    out = []
    for p in sorted(glob.glob(base + "*"))[:50]:
        shown = prefix + p[len(base):]
        out.append(shown + ("/" if os.path.isdir(p) else ""))
    return out
