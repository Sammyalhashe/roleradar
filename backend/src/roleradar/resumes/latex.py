import re

_ESCAPED_CHARS = set("&%#_${}")
_SYMBOLS = {
    "textless": "<",
    "textgreater": ">",
    "textbar": "|",
    "textasciitilde": "~",
    "textbackslash": "\\",
    "textasciicircum": "^",
    "textbullet": "•",
    "textendash": "–",
    "textemdash": "—",
    "textperiodcentered": "·",
    "cdot": "·",
    "bullet": "•",
    "ldots": "...",
    "dots": "...",
    "LaTeX": "LaTeX",
    "TeX": "TeX",
    "CC": "C++",
    "item": "\n- ",
    "newline": "\n",
    "linebreak": "\n",
    "par": "\n\n",
    "quad": " ",
    "qquad": " ",
    "hfill": " ",
    "space": " ",
    "enspace": " ",
    "lt": "<",
    "gt": ">",
    "pm": "±",
    "times": "×",
}
# Macros whose brace arguments are layout/config, not content; value is how many brace args to consume.
_DROP_ARGS = {
    "documentclass": 1,
    "usepackage": 1,
    "RequirePackage": 1,
    "newcommand": 2,
    "renewcommand": 2,
    "providecommand": 2,
    "newenvironment": 3,
    "renewenvironment": 3,
    "setlength": 2,
    "addtolength": 2,
    "setcounter": 2,
    "vspace": 1,
    "hspace": 1,
    "pagestyle": 1,
    "thispagestyle": 1,
    "fancyhf": 1,
    "titleformat": 5,
    "titlespacing": 4,
    "input": 1,
    "include": 1,
    "label": 1,
    "color": 1,
    "hypersetup": 1,
    "geometry": 1,
    "rule": 2,
    "fontsize": 2,
    "includegraphics": 1,
    "definecolor": 3,
    "pdfbookmark": 2,
    "addcontentsline": 3,
    "phantom": 1,
    "vphantom": 1,
    "hphantom": 1,
}
_ENV_ARGS = {"tabular": 1, "tabular*": 2, "tabularx": 2, "minipage": 1, "multicols": 1, "wrapfigure": 2}
_COMMENT = re.compile(r"(?<!\\)%.*$", re.M)
_DASH_RANGE = re.compile(r"(?<=[\s\d])-{2,3}(?=[\s\d])")


def latex_to_text(source: str) -> str:
    """Convert a LaTeX resume body to plain text, unwrapping macros generically (args joined by ' | ')."""
    text = _COMMENT.sub("", source)
    start, end = text.find(r"\begin{document}"), text.find(r"\end{document}")
    if start != -1:
        text = text[start + len(r"\begin{document}") : end if end > start else None]
    converted = re.sub(r"^[ \t]*-[ \t]*\n\s*", "- ", _Converter(text).run(), flags=re.M)
    return _DASH_RANGE.sub(lambda m: "—" if len(m.group()) == 3 else "–", converted)


def _join_args(args: list[str]) -> str:
    joined = ""
    for arg in filter(str.strip, args):
        joined += arg if not joined or arg[0] in ":;,.)" else f" | {arg}"
    return joined


class _Converter:
    def __init__(self, source: str):
        self.s = source
        self.i = 0

    def run(self) -> str:
        out: list[str] = []
        n = len(self.s)
        while self.i < n:
            c = self.s[self.i]
            if c == "\\":
                out.append(self._macro())
            elif c == "{":
                out.append(_Converter(self._group()).run())
            elif c in "}$":
                self.i += 1
            elif c == "~":
                out.append(" ")
                self.i += 1
            elif c == "&":
                out.append(" | ")
                self.i += 1
            else:
                out.append(c)
                self.i += 1
        return "".join(out)

    def _macro(self) -> str:
        s = self.s
        self.i += 1
        if self.i >= len(s):
            return ""
        c = s[self.i]
        if not c.isalpha():
            self.i += 1
            if c == "\\":
                self._skip_optional()
                return "\n"
            if c in _ESCAPED_CHARS:
                return c
            return " " if c in " ,;:!" else ""
        m = re.compile(r"[A-Za-z]+\*?").match(s, self.i)
        assert m is not None
        name = m.group()
        self.i = m.end()
        bare = name.rstrip("*")
        if bare == "verb" and self.i < len(s):
            delim = s[self.i]
            close = s.find(delim, self.i + 1)
            close = len(s) if close == -1 else close
            body, self.i = s[self.i + 1 : close], close + 1
            return body
        if bare in ("begin", "end"):
            env = self._group() if self._at_group() else ""
            if bare == "begin":
                self._skip_args(_ENV_ARGS.get(env, 0))
            return "\n"
        if bare in _DROP_ARGS:
            self._skip_args(_DROP_ARGS[bare])
            return ""
        if bare in _SYMBOLS:
            if s.startswith("{}", self.i):
                self.i += 2
            return _SYMBOLS[bare]
        args = self._collect_args()
        if bare == "href" and len(args) == 2:
            return args[1]
        if bare == "textcolor" and len(args) == 2:
            return args[1]
        return _join_args(args)

    def _collect_args(self) -> list[str]:
        args: list[str] = []
        while True:
            self._skip_optional()
            save = self.i
            self._skip_ws()
            if not self._at_group():
                self.i = save
                return args
            args.append(_Converter(self._group()).run().strip())

    def _skip_args(self, count: int) -> None:
        for _ in range(count):
            self._skip_optional()
            self._skip_ws()
            if self._at_group():
                self._group()
        self._skip_optional()

    def _skip_optional(self) -> None:
        if self.i < len(self.s) and self.s[self.i] == "[":
            depth = 0
            for j in range(self.i, len(self.s)):
                depth += {"[": 1, "]": -1}.get(self.s[j], 0)
                if depth == 0:
                    self.i = j + 1
                    return

    def _skip_ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t\n":
            self.i += 1

    def _at_group(self) -> bool:
        return self.i < len(self.s) and self.s[self.i] == "{"

    def _group(self) -> str:
        """Consume a balanced {...} group at self.i and return its inner source."""
        depth, start = 0, self.i
        j = self.i
        while j < len(self.s):
            ch = self.s[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    self.i = j + 1
                    return self.s[start + 1 : j]
            j += 1
        self.i = len(self.s)
        return self.s[start + 1 :]
