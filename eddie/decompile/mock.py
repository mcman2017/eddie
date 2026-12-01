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


def _audit(text: str) -> str:
    names = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M)[:3] or ["mock.missing"]
    bullets = "\n".join(f"- [[lean:{n}]] faithful: [mock] the statement was read against its Lean source." for n in names)
    return f"VERDICT: faithful\n\n## Notes\n\n{bullets}"


def _example(text: str) -> str:
    names = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M) or ["mock.missing"]
    return (f"EXAMPLE: [mock] the first zero on the critical line\n\n## Setting\n\n[mock] We illustrate "
            f"[[lean:{names[0]}]] at the first nontrivial zero. {_filler(60)}\n\n## Worked steps\n\n"
            "1. [mock] Eddie's table gives $\\gamma_1 = 14.134725$, so $\\rho_1 = \\tfrac{1}{2} + 14.134725\\,i$.\n"
            "2. [mock] Its real part is $\\operatorname{Re}(\\rho_1) = \\tfrac{1}{2}$, and $s = -2(n+1)$ never equals "
            "$\\rho_1$, so the trivial zeros play no part.\n"
            f"3. [mock] {_filler(60)}\n\n## What it shows\n\n[mock] An illustration, not part of the formal proof. "
            f"{_filler(60)}")


def _summary(text: str) -> str:
    chapters = re.findall(r"^CHAPTER (\d+) of (\d+) · [^\n]* · ([^\n]+)\n(?:.*?\n)*?BUILDS ON: ([^\n]*)", text, re.M)
    names = re.search(r"^NAMES YOU MAY TAG: (.*)$", text, re.M)
    first = (names.group(1).split(", ")[0] if names and names.group(1).strip() else None)
    steps = []
    for c, _n, title, builds in chapters:
        uses = re.findall(r"Chapter (\d+)", builds)[:1]
        tag = f" [[lean:{first}]]" if first and int(c) == len(chapters) else ""
        steps.append(f"## Step {c} · Chapter {c}: {title}\n\n[mock] Chapter {c} stands here.{tag} {_filler(30)}\n"
                     f"Uses: {', '.join(f'Chapter {u}' for u in uses) or 'none'}")
    arc = f"[mock] The arc of the proof, from its foundations to the final theorem. {_filler(160)}"
    outlook = f"[mock] What the final theorems state, and the areas the chapters join on the way. {_filler(90)}"
    return f"TITLE: [mock] the proof in {len(chapters)} steps\n\n## The arc\n\n{arc}\n\n" + "\n\n".join(steps) + \
        f"\n\n## Where the reduction leads\n\n{outlook}"


def _summary_v3(text: str) -> str:
    """Book v3's summary: the overview, an intuition and a key formula per step (tagged with one of the chapter's
    own names), the horizon and the outlook."""
    blocks = re.split(r"(?m)^(?=CHAPTER \d+ of \d+ · )", text)
    steps = []
    for b in blocks:
        m = re.match(r"CHAPTER (\d+) of (\d+) · [^\n]* · ([^\n]+)", b)
        if not m:
            continue
        c, title = m.group(1), m.group(3)
        builds = re.search(r"^BUILDS ON: ([^\n]*)", b, re.M)
        uses = re.findall(r"Chapter (\d+)", builds.group(1))[:1] if builds else []
        own = re.search(r"^THIS CHAPTER'S NAMES \(for its key formula\): ([^\n]*)", b, re.M)
        names = [n for n in (own.group(1).split(", ") if own else []) if n]
        key = (f"Key formula: $$\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$$ [[lean:{names[0]}]]\n" if names
               else "Key formula: $$\\operatorname{Re}(s) > \\tfrac{1}{2}$$\n")
        steps.append(f"## Step {c} · Chapter {c}: {title}\n\nIntuition: [mock] This step supplies what the later "
                     f"chapters use, and the proof stops without it.\n{key}[mock] Chapter {c} stands here. {_filler(30)}\n"
                     f"Uses: {', '.join(f'Chapter {u}' for u in uses) or 'none'}")
    overview = f"[mock] How the proof works, from the idea to the final theorem. {_filler(220)}"
    horizon = f"[mock] What the archive formalizes along the way. {_filler(100)}"
    outlook = f"[mock] What the final theorems state, and the areas the chapters join on the way. {_filler(90)}"
    return (f"TITLE: [mock] the proof in {len(steps)} steps\n\n## How the proof works\n\n{overview}\n\n"
            + "\n\n".join(steps) + f"\n\n## What the archive formalizes along the way\n\n{horizon}"
            f"\n\n## Where the reduction leads\n\n{outlook}")


def _summary_v4(text: str) -> str:
    """Book v4's summary: book v3's, with each step in four beats and the chapters it hands to."""
    blocks = re.split(r"(?m)^(?=CHAPTER \d+ of \d+ · )", text)
    steps = []
    for b in blocks:
        m = re.match(r"CHAPTER (\d+) of (\d+) · [^\n]* · ([^\n]+)", b)
        if not m:
            continue
        c, title = m.group(1), m.group(3)
        builds = re.search(r"^BUILDS ON: ([^\n]*)", b, re.M)
        uses = re.findall(r"Chapter (\d+)", builds.group(1))[:1] if builds else []
        hands = re.search(r"^HANDS TO \([^\n]*?\): ([^\n]*)", b, re.M)
        to = re.findall(r"Chapter (\d+)", hands.group(1))[:2] if hands else []
        own = re.search(r"^THIS CHAPTER'S NAMES \(for its key formula\): ([^\n]*)", b, re.M)
        names = [n for n in (own.group(1).split(", ") if own else []) if n]
        key = (f"Key formula: $$\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$$ [[lean:{names[0]}]]\n" if names
               else "Key formula: $$\\operatorname{Re}(s) > \\tfrac{1}{2}$$\n")
        steps.append(f"## Step {c} · Chapter {c}: {title}\n\nIntuition: [mock] This step supplies what the later "
                     f"chapters use, and the proof stops without it.\n{key}"
                     f"Setup: [mock] Chapter {c} starts from the objects its source names. {_filler(12)}\n"
                     f"Key trick: [mock] One idea carries the chapter's argument. {_filler(12)}\n"
                     f"Why it closes: [mock] The idea gives the main statement, link by link. {_filler(12)}\n"
                     f"Hands on: [mock] The chapters that build on this one take its main statement. {_filler(12)}\n"
                     f"Uses: {', '.join(f'Chapter {u}' for u in uses) or 'none'}\n"
                     f"Hands to: {', '.join(f'Chapter {u}' for u in to) or 'none'}")
    overview = f"[mock] How the proof works, from the idea to the final theorem, in the order of the argument. {_filler(240)}"
    horizon = f"[mock] What the archive formalizes along the way. {_filler(100)}"
    outlook = f"[mock] What the final theorems state, and the areas the chapters join on the way. {_filler(90)}"
    return (f"TITLE: [mock] the proof in {len(steps)} steps\n\n## How the proof works\n\n{overview}\n\n"
            + "\n\n".join(steps) + f"\n\n## What the archive formalizes along the way\n\n{horizon}"
            f"\n\n## Where the reduction leads\n\n{outlook}")


def _summary_audit(text: str, *, v3: bool = False) -> str:
    steps = sorted({int(n) for n in re.findall(r"^## Step (\d+)", text, re.M)}) or [1]
    bullets = "\n".join(f"- Step {k} faithful: [mock] the step was read against its chapter's material." for k in steps)
    if v3:
        return (f"VERDICT: faithful\n\n## Notes\n\n- Overview faithful: [mock] read against the main line.\n{bullets}\n"
                "- Horizon faithful: [mock] read against the anchors.\n- Outlook faithful: [mock] read against the final "
                "theorems.")
    return (f"VERDICT: faithful\n\n## Notes\n\n{bullets}\n- Arc faithful: [mock] read against the main line.\n"
            "- Outlook faithful: [mock] read against the final theorems.")


def respond(body: dict[str, Any]) -> str:
    text = _user_text(body)
    head = (body.get("instructions") or "").split(" ", 2)
    marker, version = head[0], (head[1] if len(head) > 1 else "")
    if marker == "EDDIE-DECOMPILE-AUDIT":
        return _audit(text)
    if marker == "EDDIE-DECOMPILE-SUMMARY-AUDIT":
        return _summary_audit(text, v3=version in ("sa2", "sa3"))
    if marker == "EDDIE-DECOMPILE-EXAMPLE":
        out = _example(text)
        return ("## Review\n\n- [mock] checked.\n\n" + out) if "· refine" in (body.get("instructions") or "") else out
    if marker == "EDDIE-DECOMPILE-SUMMARY":
        return _summary_v4(text) if version == "su3" else _summary_v3(text) if version == "su2" else _summary(text)
    names = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M) or ["mock.missing"]
    first, second = names[0], names[min(1, len(names) - 1)]
    entries = _entries(text)
    refine = "· refine" in (body.get("instructions") or "")
    beats = ""
    if "THE TASK (book v4)" in text and "[mock:no-beats]" not in text:  # a book-v4 revision carries the four beats
        beats = ("\n\n**Setup.** [mock] The argument starts from the objects the source names. " + _filler(10)
                 + "\n\n**Key trick.** [mock] One idea carries the argument. " + _filler(10)
                 + "\n\n**Why it closes.** [mock] The idea gives the main statement, link by link. " + _filler(10)
                 + "\n\n**Hands on.** [mock] The chapters that build on this one take the main statement. " + _filler(10))
    sections = [
        f"## {SECTIONS[0]}\n\n{_filler(150)} In symbols, the goal is a statement about $s \\in \\mathbb{{C}}$ with "
        f"$\\operatorname{{Re}}(s) > \\tfrac{{1}}{{2}}$.{beats}",
        f"## {SECTIONS[1]}\n\n**Definition 1.** [[lean:{second}]] [mock] The object named in the source, written "
        f"$P(s)$ for $s \\in \\mathbb{{C}}$.{_conditions(entries, second)}\n\n{_filler(120)}",
        f"## {SECTIONS[2]}\n\n**Lemma 2.** [[lean:{second}]] [mock] {_assume(entries, second)}For every $n \\in \\mathbb{{N}}$,"
        f"{_conditions(entries, second)}\n\n$$\n\\sum_{{k=1}}^{{n}} k = \\frac{{n(n+1)}}{{2}}.\n$$\n\n{_filler(120)}",
        f"## {SECTIONS[3]}\n\n**Theorem 3.** [[lean:{first}]] [mock] {_assume(entries, first)}For every $s \\in \\mathbb{{C}}$, "
        f"the chapter's main statement holds.{_conditions(entries, first)}\n\n"
        f"**Proof.**\n\n1. {_filler(60)}\n2. {_filler(60)}\n\nThis completes the rehearsal proof. ∎",
    ]
    chapter = f"HEADLINE: [mock] a rehearsal proof chapter citing {first}\n\n" + "\n\n".join(sections)
    if refine:
        return "## Review\n\n- [mock] every statement was read against its Lean source.\n\n" + chapter
    return chapter
