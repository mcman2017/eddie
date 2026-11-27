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


def _assume(text: str, name: str) -> str:
    """'Assume P [[lean:P]]. ' for each named hypothesis `(h : P)` of `name`'s statement in the source list."""
    m = re.search(rf"^\[L\d+\] \w+ {re.escape(name)}\b.*?\n(.*?)(?=^\[[LM]\d+\] |\Z)", text, re.M | re.S)
    head = (m.group(1) if m else "").split(":=", 1)[0]
    listed = set(re.findall(r"^\[[LM]\d+\] \w+ (\S+)", text, re.M))  # only names the source list declares
    props = [p for p in dict.fromkeys(re.findall(r"\(\s*\w+\s*:\s*([A-Za-z_][\w.]*)\s*\)", head)) if p in listed]
    return "".join(f"Assume {p.rsplit('.', 1)[-1]} [[lean:{p}]]. " for p in props)


def respond(body: dict[str, Any]) -> str:
    text = _user_text(body)
    names = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M) or ["mock.missing"]
    first, second = names[0], names[min(1, len(names) - 1)]
    refine = "· refine" in (body.get("instructions") or "")
    sections = [
        f"## {SECTIONS[0]}\n\n{_filler(150)} In symbols, the goal is a statement about $s \\in \\mathbb{{C}}$ with "
        f"$\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$.",
        f"## {SECTIONS[1]}\n\n**Definition 1.** [[lean:{second}]] [mock] The object named in the source, written "
        f"$P(s)$ for $s \\in \\mathbb{{C}}$.\n\n{_filler(120)}",
        f"## {SECTIONS[2]}\n\n**Lemma 2.** [[lean:{second}]] [mock] For every $n \\in \\mathbb{{N}}$,\n\n"
        f"$$\n\\sum_{{k=1}}^{{n}} k = \\frac{{n(n+1)}}{{2}}.\n$$\n\n{_filler(120)}",
        f"## {SECTIONS[3]}\n\n**Theorem 3.** [[lean:{first}]] [mock] {_assume(text, first)}For every $s \\in \\mathbb{{C}}$ "
        f"with $\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$, the chapter's main statement holds.\n\n"
        f"**Proof.**\n\n1. {_filler(60)}\n2. {_filler(60)}\n\nThis completes the rehearsal proof. ∎",
    ]
    chapter = f"HEADLINE: [mock] a rehearsal proof chapter citing {first}\n\n" + "\n\n".join(sections)
    if refine:
        return "## Review\n\n- [mock] every statement was read against its Lean source.\n\n" + chapter
    return chapter
