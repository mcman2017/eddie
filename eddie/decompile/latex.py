"""Math in proof chapters: the `$` / `$$` splitter, and a structural check of each formula.

`web/src/MathProse.tsx` renders with exactly these rules, so keep the two in step:

* Markdown blocks are separated by blank lines, and math never spans a blank line.
* A `code` span (one or more backticks, closed by the same run) is opaque: no math inside.
* `\\$` outside math is a literal dollar sign.
* `$$ … $$` is display math. It may span several lines of one block.
* `$ … $` is inline math when the opening `$` is followed by a non-space character and the
  closing `$` is preceded by a non-space character and not followed by a digit (pandoc's rule,
  so "costs $5 and $10" never turns into math). Inside math a backslash escapes the next
  character, so `\\$` and `\\\\` never close it.
* Any other `$` is stray. The checks refuse it; the renderer shows it as text.

KaTeX itself is the final judge (`scripts/katex_check.mjs`). This module catches what can be
caught without it: delimiters, braces, `\\left`/`\\right`, environments and unsafe macros.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ALLOWED_ENVS = frozenset({
    "aligned", "alignedat", "gathered", "split", "cases", "dcases", "rcases", "matrix", "pmatrix", "bmatrix",
    "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix", "array", "subarray", "align", "align*", "gather", "gather*",
    "equation", "equation*",
})
FORBIDDEN_MACROS = re.compile(
    r"\\(?:href|url|includegraphics|html[A-Za-z]*|def|gdef|edef|xdef|let|newcommand|renewcommand|providecommand|"
    r"DeclareMathOperator|input|include|write|immediate|label|ref|eqref|tag|color|textcolor|colorbox)(?![A-Za-z])"
)
LEFT = re.compile(r"\\left(?![A-Za-z])")
RIGHT = re.compile(r"\\right(?![A-Za-z])")
ENV = re.compile(r"\\(begin|end)\s*\{([^}]*)\}")
MAX_MATH_CHARS = 1_500
DIGITS = frozenset("0123456789")  # ASCII only, exactly as the renderer's /[0-9]/ (nothing is a digit at the end)
_BLANK = re.compile(r"\n(?:[ \t]*\n)+")


@dataclass(frozen=True)
class Segment:
    kind: str  # text | code | inline | display | stray
    text: str


def blocks(md: str) -> list[str]:
    """Markdown blocks: runs of non-blank lines."""
    return [b.strip("\n") for b in _BLANK.split(md.replace("\r\n", "\n")) if b.strip()]


def _display_close(s: str, start: int) -> int:
    j = start
    while True:
        k = s.find("$$", j)
        if k == -1:
            return -1
        if s[k - 1] == "\\" and (k < 2 or s[k - 2] != "\\"):
            j = k + 1  # `\$` inside math is a literal dollar, not a closer
            continue
        return k


def _inline_close(s: str, start: int) -> int:
    n, j = len(s), start
    while j < n:
        ch = s[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "$":
            nxt = s[j + 1] if j + 1 < n else ""
            if not s[j - 1].isspace() and nxt not in DIGITS:
                return j
        j += 1
    return -1


def split_math(block: str) -> list[Segment]:
    """One block of Markdown, cut into text, code, inline math, display math and stray dollars."""
    out: list[Segment] = []
    buf: list[str] = []
    n, i = len(block), 0

    def flush() -> None:
        if buf:
            out.append(Segment("text", "".join(buf)))
            buf.clear()

    while i < n:
        ch = block[i]
        if ch == "\\" and i + 1 < n and block[i + 1] == "$":
            buf.append("$")
            i += 2
            continue
        if ch == "`":
            j = i
            while j < n and block[j] == "`":
                j += 1
            run = block[i:j]
            k = block.find(run, j)
            if k == -1:
                buf.append(run)
                i = j
                continue
            flush()
            out.append(Segment("code", block[j:k]))
            i = k + len(run)
            continue
        if ch == "$":
            if i + 1 < n and block[i + 1] == "$":
                close = _display_close(block, i + 2)
                flush()
                if close == -1:
                    out.append(Segment("stray", "$$"))
                    i += 2
                else:
                    out.append(Segment("display", block[i + 2 : close]))
                    i = close + 2
                continue
            if i + 1 < n and not block[i + 1].isspace():
                close = _inline_close(block, i + 1)
                if close != -1:
                    flush()
                    out.append(Segment("inline", block[i + 1 : close]))
                    i = close + 1
                    continue
            flush()
            out.append(Segment("stray", "$"))
            i += 1
            continue
        buf.append(ch)
        i += 1
    flush()
    return out


def tex_problems(tex: str) -> list[str]:
    """What is structurally wrong with one formula (empty list: nothing found)."""
    problems: list[str] = []
    if not tex.strip():
        return ["empty formula"]
    if len(tex) > MAX_MATH_CHARS:
        problems.append(f"formula longer than {MAX_MATH_CHARS} characters")
    depth, i = 0, 0
    while i < len(tex):
        ch = tex[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                problems.append("a } with no matching {")
                depth = 0
        i += 1
    if depth > 0:
        problems.append(f"{depth} unclosed {{")
    lefts, rights = len(LEFT.findall(tex)), len(RIGHT.findall(tex))
    if lefts != rights:
        problems.append(f"\\left and \\right do not pair ({lefts} vs {rights})")
    stack: list[str] = []
    for m in ENV.finditer(tex):
        kind, env = m.group(1), m.group(2).strip()
        if kind == "begin":
            if env not in ALLOWED_ENVS:
                problems.append(f"environment {env!r} is not allowed")
            stack.append(env)
        elif not stack or stack.pop() != env:
            problems.append(f"\\end{{{env}}} does not close the open environment")
    if stack:
        problems.append("unclosed environment " + ", ".join(repr(e) for e in stack))
    bad = sorted(set(FORBIDDEN_MACROS.findall(tex)))
    if bad:
        problems.append("forbidden macro " + ", ".join(bad))
    return problems


def excerpt(text: str, n: int = 60) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= n else flat[: n - 1] + "…"


def math_segments(md: str) -> tuple[list[Segment], list[str]]:
    """Every formula in a document, and the structural problems found while splitting it."""
    formulas: list[Segment] = []
    problems: list[str] = []
    for block in blocks(md):
        for seg in split_math(block):
            if seg.kind == "stray":
                problems.append(f"stray {seg.text} near {excerpt(block)!r}: close the formula, or write \\$ for a dollar sign")
            elif seg.kind in ("inline", "display"):
                formulas.append(seg)
                problems += [f"{p} in {excerpt(seg.text)!r}" for p in tex_problems(seg.text)]
    return formulas, problems


def prose_text(md: str) -> str:
    """The document with code and math removed (what the prose checks look at)."""
    parts = []
    for block in blocks(md):
        parts.append("".join(s.text if s.kind == "text" else " " for s in split_math(block)))
    return "\n\n".join(parts)


_TEXT_ARG = re.compile(r"\\(text|mathrm|operatorname|texttt|textit|textbf|textsf|mathit)\{([^{}]*)\}")
_BARE_UNDERSCORE = re.compile(r"(?<!\\)_")
_CODE_RUN = re.compile(r"(`+)(.*?)\1", re.S)


def escape_text_underscores(md: str) -> tuple[str, int]:
    """`\\text{closed_of_min}` does not render (KaTeX reads `_` as a subscript); `\\text{closed\\_of\\_min}`
    does, and says the same. Escapes bare underscores inside text-like macros, outside code spans.
    Returns the text and how many underscores were escaped."""
    count = 0

    def arg(m: re.Match[str]) -> str:
        nonlocal count
        fixed, n = _BARE_UNDERSCORE.subn(r"\\_", m.group(2))
        count += n
        return f"\\{m.group(1)}{{{fixed}}}"

    out, last = [], 0
    for m in _CODE_RUN.finditer(md):
        out.append(_TEXT_ARG.sub(arg, md[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_TEXT_ARG.sub(arg, md[last:]))
    return "".join(out), count
