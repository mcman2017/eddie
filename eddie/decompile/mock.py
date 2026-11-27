"""Canned decompiler replies for the $0 mock backend: well-formed, plainly marked `[mock]`.

They cite real names from the request's own source list, so the parse, the checks, the preview
store, the API and the UI all run for real on a rehearsal; the text itself is filler.
"""

from __future__ import annotations

import re
from typing import Any

from eddie.decompile.parse import SECTIONS

_FILLER = ("[mock] This sentence stands in for the exposition a model writes on a real run, so that the length checks, "
           "the renderer and the reader can be exercised at no cost.")


def _user_text(body: dict[str, Any]) -> str:
    return "\n".join(part.get("text", "") for msg in body.get("input", []) for part in msg.get("content", [])
                     if part.get("type") == "input_text")


def _filler(words: int) -> str:
    n = len(_FILLER.split())
    return " ".join([_FILLER] * max(1, words // n))


_ENTRY = re.compile(r"^\[[LM]\d+\] (\w+) (\S+)[^\n]*\n```lean\n(.*?)\n```", re.M | re.S)
_REL = {">": ">", "<": "<", "≥": "\\ge", "≤": "\\le", "=": "=", "≠": "\\neq"}


def _entries(text: str) -> dict[str, tuple[str, str]]:
    """name -> (kind, Lean text) for every declaration in the request's source list."""
    return {m.group(2): (m.group(1), m.group(3)) for m in _ENTRY.finditer(text)}


def _full(entries: dict[str, tuple[str, str]], token: str) -> str | None:
    if token in entries:
        return token
    owners = [n for n in entries if n.endswith("." + token)]
    return owners[0] if len(owners) == 1 else None


def _head(kind: str, code: str) -> str:
    """What a declaration states: a Prop definition's whole text, otherwise the text before `:=`."""
    return code if kind in ("def", "abbrev") and re.search(r":\s*Prop\s*:=", code) else code.split(":=", 1)[0]


def _assume(entries: dict[str, tuple[str, str]], name: str) -> str:
    """'Assume P [[lean:P]]. ' for each named hypothesis `(h : P)` of `name` that the source list declares."""
    head = entries.get(name, ("", ""))[1].split(":=", 1)[0]
    props = [f for f in dict.fromkeys(_full(entries, p) for p in re.findall(r"\(\s*\w+\s*:\s*([A-Za-z_][\w.]*)\s*\)", head))
             if f and entries[f][0] in ("def", "abbrev")]
    return "".join(f"Assume {p.rsplit('.', 1)[-1]} [[lean:{p}]]. " for p in props)


def _conditions(entries: dict[str, tuple[str, str]], name: str) -> str:
    """The real-part conditions `name` states (with those of a named Prop it concludes), as formulas."""
    from eddie.decompile.checks import _conclusion, re_facts_lean

    kind, code = entries.get(name, ("", ""))
    head = _head(kind, code)
    facts = set(re_facts_lean(head))
    if kind in ("theorem", "lemma"):
        for token in re.findall(r"[A-Za-z_][\w.']*", _conclusion(head)):
            full = _full(entries, token)
            if full and full != name:
                facts |= re_facts_lean(_head(*entries[full]))
    parts = [f"$\\operatorname{{Re}}(s) {_REL[o]} {'\\tfrac{1}{2}' if v == '1/2' else v}$" for o, v in sorted(facts)]
    return f" Its conditions: {', '.join(parts)}." if parts else ""


def respond(body: dict[str, Any]) -> str:
    text = _user_text(body)
    names = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M) or ["mock.missing"]
    first, second = names[0], names[min(1, len(names) - 1)]
    entries = _entries(text)
    refine = "· refine" in (body.get("instructions") or "")
    sections = [
        f"## {SECTIONS[0]}\n\n{_filler(150)} In symbols, the goal is a statement about $s \\in \\mathbb{{C}}$ with "
        f"$\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$.",
        f"## {SECTIONS[1]}\n\n**Definition 1.** [[lean:{second}]] [mock] The object named in the source, written "
        f"$P(s)$ for $s \\in \\mathbb{{C}}$.{_conditions(entries, second)}\n\n{_filler(120)}",
        f"## {SECTIONS[2]}\n\n**Lemma 2.** [[lean:{second}]] [mock] {_assume(entries, second)}For every $n \\in \\mathbb{{N}}$,"
        f"{_conditions(entries, second)}\n\n$$\n\\sum_{{k=1}}^{{n}} k = \\frac{{n(n+1)}}{{2}}.\n$$\n\n{_filler(120)}",
        f"## {SECTIONS[3]}\n\n**Theorem 3.** [[lean:{first}]] [mock] {_assume(entries, first)}For every $s \\in \\mathbb{{C}}$ "
        f"with $\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$, the chapter's main statement holds.{_conditions(entries, first)}\n\n"
        f"**Proof.**\n\n1. {_filler(60)}\n2. {_filler(60)}\n\nThis completes the rehearsal proof. ∎",
    ]
    chapter = f"HEADLINE: [mock] a rehearsal proof chapter citing {first}\n\n" + "\n\n".join(sections)
    if refine:
        return "## Review\n\n- [mock] every statement was read against its Lean source.\n\n" + chapter
    return chapter
