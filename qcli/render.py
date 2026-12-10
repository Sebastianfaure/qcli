"""Streaming markdown -> terminal colors.

Text is styled as it arrives, token by token: only a few characters are ever held back
(the start of a line until we know if it is a heading/bullet/fence, a lone `*`, or a
word inside a code block until we know if it is a keyword). Output never depends on
how the text was split into chunks.
"""
import re

KEYWORDS = set("""
def class return if elif else for while in import from as with try except finally raise lambda
yield async await pass break continue not and or is None True False del global nonlocal assert
function const let var new this typeof instanceof switch case default do fn mut pub struct enum
impl use match trait mod where loop func package go defer interface map chan select type echo
then fi done esac local export public private protected static void int float double char bool
string null nil true false self super extends implements throw throws catch final abstract
SELECT FROM WHERE INSERT UPDATE DELETE JOIN ON GROUP BY ORDER LIMIT CREATE TABLE AND OR NOT
""".split())
HASH_COMMENT = {"python", "py", "sh", "bash", "zsh", "shell", "ruby", "rb", "yaml", "yml", "toml",
                "perl", "r", "make", "makefile", "dockerfile", "conf", "ini", "nix", ""}
WORD = re.compile(r"[A-Za-z0-9_]")
BULLET = re.compile(r"^(\s*)([-*+]) ")
NUMBER = re.compile(r"^(\s*)(\d+[.)]) ")
HEADING = re.compile(r"^(#{1,6}) ")
QUOTE = re.compile(r"^(\s*)> ?")
HR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
PENDING = re.compile(r"^\s*(#{0,6}|[-*+_]*|\d{0,4}[.)]?|>|`{0,3}|~{0,3})$")
FENCE = re.compile(r"^\s*(```|~~~)\s*([\w+#.-]*)")


def _rgb(r, g, b):
    return f"38;2;{r};{g};{b}"


class Theme:
    heading = "1;" + _rgb(167, 139, 250)
    bold = "1"
    italic = "3"
    code = _rgb(125, 211, 252)
    block = _rgb(226, 232, 240)
    keyword = _rgb(192, 132, 252)
    string = _rgb(134, 239, 172)
    comment = "3;" + _rgb(100, 116, 139)
    number = _rgb(251, 191, 36)
    marker = _rgb(129, 140, 248)
    rule = _rgb(71, 85, 105)
    fence = _rgb(100, 116, 139)
    quote = "3;" + _rgb(148, 163, 184)


class Markdown:
    def __init__(self, write, color=True, width=80):
        self.write_raw, self.color, self.width = write, color, width
        self.buf = ""
        self.line_start = True
        self.bold = self.italic = self.code = self.heading = self.quote = False
        self.fence = None          # language of the open code block, or None
        self.word = ""
        self.string = None         # quote char of an open string inside a code block
        self.comment = False
        self.current = None        # SGR codes last written

    # -- output helpers
    def _style(self, codes):
        if not self.color:
            return
        if codes != self.current:
            self.write_raw("\033[0m" + (f"\033[{codes}m" if codes else ""))
            self.current = codes

    def _inline_style(self):
        parts = []
        if self.heading:
            parts.append(Theme.heading)
        if self.quote:
            parts.append(Theme.quote)
        if self.bold:
            parts.append(Theme.bold)
        if self.italic:
            parts.append(Theme.italic)
        if self.code:
            parts.append(Theme.code)
        return ";".join(parts)

    def _emit(self, text, codes=None):
        self._style(self._inline_style() if codes is None else codes)
        self.write_raw(text)

    # -- public
    def feed(self, text):
        self.buf += text
        self._drain(final=False)

    def finish(self):
        self._drain(final=True)
        self._flush_word()
        self._style("")
        self.current = None

    # -- parsing
    def _drain(self, final):
        while self.buf:
            if self.line_start:
                if not self._line_prefix(final):
                    return
                continue
            if self.fence is not None:
                if not self._code_char(final):
                    return
            elif not self._inline_char(final):
                return

    def _line_prefix(self, final):
        nl = self.buf.find("\n")
        line = self.buf if nl == -1 else self.buf[:nl]
        complete = nl != -1 or final
        if self.fence is not None:
            stripped = line.lstrip()
            if not complete and ("```".startswith(stripped) or "~~~".startswith(stripped)):
                return False  # might be the closing fence
            if FENCE.match(line):
                self.buf = self.buf[len(line) + (1 if nl != -1 else 0):]
                self._emit("╰─" if self.color else "```", Theme.fence)
                self._style("")
                self.write_raw("\n")
                self.fence = None
                return True
            self.line_start = False
            return True
        if not complete and (PENDING.match(line) or line.lstrip().startswith(("```", "~~~"))):
            return False  # too early to tell what this line is (or need the whole fence line)
        m = FENCE.match(line)
        if m:
            self.fence = m[2].lower()
            self.buf = self.buf[len(line) + (1 if nl != -1 else 0):]
            label = f"╭─ {self.fence}" if self.fence else "╭─"
            self._emit(label if self.color else line, Theme.fence)
            self._style("")
            self.write_raw("\n")
            return True
        if complete and HR.match(line):
            self.buf = self.buf[len(line):]
            self._emit("─" * min(self.width, 60) if self.color else line, Theme.rule)
            self.line_start = False
            return True
        m = HEADING.match(line)
        if m:
            self.buf = self.buf[len(m[0]):]
            self.heading = True
            if not self.color:
                self.write_raw(m[0])
        else:
            m = BULLET.match(line) or NUMBER.match(line)
            if m:
                self.buf = self.buf[len(m[0]):]
                mark = "•" if m[2] in "-*+" else m[2]
                self._emit(m[1] + (mark if self.color else m[2]) + " ", Theme.marker)
            else:
                m = QUOTE.match(line)
                if m and line.strip():
                    self.buf = self.buf[len(m[0]):]
                    self._emit(m[1] + ("│ " if self.color else "> "), Theme.marker)
                    self.quote = True
        self.line_start = False
        return True

    def _newline(self):
        self.bold = self.italic = self.code = self.heading = self.quote = False
        self._style("")
        self.write_raw("\n")
        self.line_start = True

    def _inline_char(self, final):
        c = self.buf[0]
        if c == "\n":
            self.buf = self.buf[1:]
            self._newline()
            return True
        if c == "`":
            self.buf = self.buf[1:]
            self.code = not self.code
            if not self.color:
                self.write_raw("`")
            return True
        if c in "*_" and not self.code:
            if len(self.buf) < 2 and not final:
                return False
            if self.buf[1:2] == c:
                self.buf = self.buf[2:]
                self.bold = not self.bold
                if not self.color:
                    self.write_raw(c * 2)
                return True
            # single * or _: italic only when it hugs a word (avoids 2 * 3 and snake_case)
            prev_space = getattr(self, "_prev", " ") in " \t("
            nxt = self.buf[1:2]
            if c == "*" and ((prev_space and nxt and not nxt.isspace()) or (self.italic and getattr(self, "_prev", " ") not in " \t")):
                self.buf = self.buf[1:]
                self.italic = not self.italic
                if not self.color:
                    self.write_raw("*")
                return True
        self.buf = self.buf[1:]
        self._prev = c
        self._emit(c)
        return True

    # -- code blocks with light syntax colors
    def _flush_word(self):
        if not self.word:
            return
        w, self.word = self.word, ""
        if self.fence is None:
            self._emit(w)
        elif w in KEYWORDS:
            self._emit(w, Theme.keyword)
        elif w[0].isdigit():
            self._emit(w, Theme.number)
        else:
            self._emit(w, Theme.block)

    def _code_char(self, final):
        c = self.buf[0]
        if c == "\n":
            self.buf = self.buf[1:]
            self._flush_word()
            self.comment, self.string = False, None
            self._style("")
            self.write_raw("\n")
            self.line_start = True
            return True
        if self.comment:
            self.buf = self.buf[1:]
            self._emit(c, Theme.comment)
            return True
        if self.string:
            self.buf = self.buf[1:]
            self._emit(c, Theme.string)
            if c == self.string and getattr(self, "_esc", False) is False:
                self.string = None
            self._esc = (c == "\\") and not getattr(self, "_esc", False)
            return True
        if WORD.match(c):
            self.buf = self.buf[1:]
            self.word += c
            return True
        self._flush_word()
        if c == "#" and self.fence in HASH_COMMENT:
            self.comment = True
            self.buf = self.buf[1:]
            self._emit(c, Theme.comment)
            return True
        if c == "/":
            if len(self.buf) < 2 and not final:
                return False
            if self.buf[1:2] == "/" and self.fence not in HASH_COMMENT - {""}:
                self.comment = True
                self.buf = self.buf[2:]
                self._emit("//", Theme.comment)
                return True
        if c in "\"'`":
            self.string, self._esc = c, False
            self.buf = self.buf[1:]
            self._emit(c, Theme.string)
            return True
        self.buf = self.buf[1:]
        self._emit(c, Theme.block)
        return True
