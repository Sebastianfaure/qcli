"""Colors, the logo, and small terminal helpers. Chrome goes to stderr, answers to stdout."""
import os
import sys

COLOR = sys.stderr.isatty() and not os.environ.get("NO_COLOR")
TTY = sys.stderr.isatty()


def _sgr(code):
    return f"\033[{code}m" if COLOR else ""


def rgb(r, g, b):
    return _sgr(f"38;2;{r};{g};{b}")


RESET, BOLD, DIM, ITALIC = _sgr("0"), _sgr("1"), _sgr("2"), _sgr("3")
ACCENT = rgb(129, 140, 248)
GOOD = rgb(52, 211, 153)
WARN = rgb(251, 191, 36)
ERR = rgb(248, 113, 113)

GRADIENT = [(216, 140, 252), (192, 132, 252), (167, 139, 250), (129, 140, 248),
            (96, 165, 250), (56, 189, 248), (34, 211, 238), (45, 212, 191), (52, 211, 153)]

# A lowercase q: the bowl, a locked core in the middle, and the descender.
LOGO = [
    "  ▄██████▄ ██",
    " ██▀    ▀████",
    " ██  ▄▄  ▀███",
    " ██  ██   ███",
    " ██  ▀▀  ▄███",
    " ██▄    ▄████",
    "  ▀██████▀ ██",
    "           ██▄▄▄",
    "            ▀▀▀▀",
]


def banner(info):
    width = max(len(r) for r in LOGO) + 4
    for i, row in enumerate(LOGO):
        line = info[i] if i < len(info) else ""
        sys.stderr.write(f"{rgb(*GRADIENT[i])}{BOLD}{row.ljust(width)}{RESET}{line}\n")
    sys.stderr.write("\n")
    sys.stderr.flush()


def err(msg):
    sys.stderr.write(f"{ERR}{msg}{RESET}\n")
    sys.stderr.flush()


def note(msg):
    sys.stderr.write(f"{DIM}{msg}{RESET}\n")
    sys.stderr.flush()


def status(msg):
    """A transient one-line status (overwritten by the next status or clear_status)."""
    if TTY:
        sys.stderr.write(f"\r\033[K{DIM}{msg}{RESET}")
        sys.stderr.flush()


def clear_status():
    if TTY:
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()


def ask_tty(prompt):
    """Ask a question on the terminal even when stdin is a pipe. No tty means 'no'."""
    sys.stderr.write(prompt)
    sys.stderr.flush()
    try:
        if sys.stdin.isatty():
            return sys.stdin.readline().strip().lower()
        with open("/dev/tty") as tty:
            return tty.readline().strip().lower()
    except OSError:
        sys.stderr.write("(no terminal to ask on - declined)\n")
        return "n"
