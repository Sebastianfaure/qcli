"""Colors, the logo, the spinner, and small terminal helpers.

Chrome (status, stats, tool notes) goes to stderr; answers go to stdout, so `q ... > file`
captures only the answer.
"""
import base64
import os
import shutil
import subprocess
import sys
import threading
import time

COLOR = sys.stderr.isatty() and not os.environ.get("NO_COLOR")
TTY = sys.stderr.isatty()


def _sgr(code):
    return f"\033[{code}m" if COLOR else ""


def rgb(r, g, b):
    return _sgr(f"38;2;{r};{g};{b}")


def bg(r, g, b):
    return _sgr(f"48;2;{r};{g};{b}")


RESET, BOLD, DIM, ITALIC = _sgr("0"), _sgr("1"), _sgr("2"), _sgr("3")
ACCENT = rgb(129, 140, 248)     # indigo: prompt, commands
GOOD = rgb(52, 211, 153)        # green: success
WARN = rgb(251, 191, 36)        # amber: tool calls, approvals
ERR = rgb(248, 113, 113)        # red: errors
THINK = rgb(167, 139, 250)      # violet: thinking
SKILL = rgb(232, 121, 249)      # pink: skills
MUTED = rgb(100, 116, 139)      # slate: stats
SEP = rgb(76, 70, 130)          # separator line
USER_BG = bg(42, 40, 66)        # your message
USER_FG = rgb(237, 233, 254)
USER_MARK = rgb(167, 139, 250)

# The logo: a terminal chevron, a q, and a cursor under its stem (assets/logo.svg).
LOGO_CHEVRON = rgb(56, 189, 248)
LOGO_Q = rgb(226, 232, 240)
LOGO = [  # (chevron part, q part)
    ("        ", "             "),
    ("██▄     ", "  ▄██████▄ ██"),
    (" ▀██▄   ", " ██▀    ▀████"),
    ("   ▀██▄ ", " ██        ██"),
    ("   ▄██▀ ", " ██        ██"),
    (" ▄██▀   ", " ██▄    ▄████"),
    ("██▀     ", "  ▀██████▀ ██"),
    ("        ", "           ██"),
    ("        ", "         ▄▄▄▄▄"),  # the cursor
]
LOGO_WIDTH = 8 + 14


_lock = threading.Lock()


def width():
    return max(20, min(shutil.get_terminal_size((80, 24)).columns, 200))


def write(s):
    with _lock:
        sys.stderr.write(s)
        sys.stderr.flush()


def banner(info):
    for i, (chev, q) in enumerate(LOGO):
        line = info[i] if i < len(info) else ""
        qcolor = LOGO_CHEVRON if i == len(LOGO) - 1 else LOGO_Q
        art = f"{LOGO_CHEVRON}{BOLD}{chev}{RESET}{qcolor}{BOLD}{q.ljust(LOGO_WIDTH - 8)}{RESET}"
        write(f"{art}   {line}\n")
    separator()


def separator():
    write(f"{SEP}{'_' * width()}{RESET}\n\n" if COLOR else "\n")


def user_block(lines):
    """Redraw what you typed as a highlighted block (like Claude Code does)."""
    w = width()
    for i, line in enumerate(lines or [""]):
        mark = "›" if i == 0 else " "
        text = f" {mark} {line}"
        pad = max(0, w - len(text))
        write(f"{USER_BG}{USER_MARK}{BOLD} {mark}{RESET}{USER_BG}{USER_FG} {line}{' ' * pad}{RESET}\n")
    write("\n")


def err(msg):
    write(f"{ERR}{msg}{RESET}\n")


def note(msg, color=None):
    write(f"{color or DIM}{msg}{RESET}\n")


def status(msg):
    """A transient one-line status (overwritten by the next status or clear_status)."""
    if TTY:
        write(f"\r\033[K{DIM}{msg}{RESET}")


def clear_status():
    if TTY:
        write("\r\033[K")


class Spinner:
    """Animated status line on stderr, updated from a background thread."""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self):
        self.msg, self.color, self._stop, self._t, self.t0 = "", THINK, None, None, 0

    def start(self, msg, color=None):
        self.msg, self.color = msg, color or THINK
        if not TTY or self._t:
            return
        self.t0 = time.time()
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def update(self, msg):
        self.msg = msg

    def _run(self):
        i = 0
        while not self._stop.wait(0.1):
            i += 1
            secs = time.time() - self.t0
            write(f"\r\033[K{self.color}{self.FRAMES[i % len(self.FRAMES)]} {self.msg}{RESET} "
                  f"{MUTED}{secs:.0f}s{RESET}")

    def stop(self):
        if self._t:
            self._stop.set()
            self._t.join()
            self._t = None
            write("\r\033[K")


def can_ask():
    if sys.stdin.isatty():
        return True
    try:
        open("/dev/tty").close()
        return True
    except OSError:
        return False


def ask_tty(prompt):
    """Ask a question on the terminal even when stdin is a pipe. No tty means 'no'."""
    write(prompt)
    try:
        if sys.stdin.isatty():
            return sys.stdin.readline().strip().lower()
        with open("/dev/tty") as tty:
            return tty.readline().strip().lower()
    except OSError:
        write("(no terminal to ask on - declined)\n")
        return "n"


def set_title(title):
    if TTY:
        write(f"\033]0;{title}\007")


def copy(text):
    """Copy to the clipboard. Returns how, or None."""
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"],
                ["pbcopy"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode(), check=True, timeout=5)
                return cmd[0]
            except (subprocess.SubprocessError, OSError):
                continue
    if TTY:  # OSC 52: the terminal itself sets the clipboard (works over ssh, and in tmux)
        # tmux understands OSC 52 itself (set-clipboard is on by default) and passes it on
        write(f"\033]52;c;{base64.b64encode(text.encode()).decode()}\a")
        return "terminal (OSC 52)"
    return None
