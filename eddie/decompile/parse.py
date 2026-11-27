"""Read a decompiler reply back: the headline, the four sections, and (on a refine pass) the review.

A reply is plain Markdown, never JSON, so the LaTeX backslashes reach us exactly as written.
Anything a reasoning model leaks before the answer (`<think>…</think>`) is dropped, and the
`## Review` notes of a refine pass are split off: `proof_md` only ever holds the chapter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SECTIONS = (
    "Mathematical goal and intuition",
    "Key definitions and objects",
    "Intermediate lemmas and chokepoint reductions",
    "Main theorem and step-by-step proof",
)
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"^\s*```[A-Za-z]*\s*\n(.*)\n\s*```\s*$", re.S)
# one line ("HEADLINE: text"), or the label alone with the text on the next line, never a heading
_HEADLINE = re.compile(r"^[ \t]*\**[ \t]*HEADLINE[ \t]*:\**[ \t]*(?:\n[ \t]*(?![#\s]))?([^\s][^\n]*?)[ \t]*$", re.I | re.M)
_H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)
_REVIEW = re.compile(r"^##[ \t]+Review\b.*$", re.I | re.M)


def _key(title: str) -> str:
    t = title.lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(w for w in t.split() if w not in {"the", "s"})


_SECTION_KEYS = {_key(s): s for s in SECTIONS}
# looser matches for the wordings a model tends to produce
_ALIASES = {
    "goal and intuition": SECTIONS[0], "mathematical goal": SECTIONS[0], "goal": SECTIONS[0],
    "key definitions": SECTIONS[1], "definitions and objects": SECTIONS[1], "definitions": SECTIONS[1],
    "intermediate lemmas": SECTIONS[2], "lemmas and reductions": SECTIONS[2], "lemmas and chokepoint reductions": SECTIONS[2],
    "chokepoint reductions": SECTIONS[2], "intermediate lemmas chokepoint reductions": SECTIONS[2],
    "main theorem and proof": SECTIONS[3], "main theorem": SECTIONS[3], "main theorems and step by step proof": SECTIONS[3],
    "main theorem step by step proof": SECTIONS[3], "main theorem and step by step proof reduction": SECTIONS[3],
}


def section_for(title: str) -> str | None:
    k = _key(title)
    return _SECTION_KEYS.get(k) or _ALIASES.get(k)


@dataclass
class ProofDoc:
    headline: str | None
    sections: list[tuple[str, str]]
    review: str | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def markdown(self) -> str:
        """The canonical chapter text: the four `##` sections, nothing else."""
        return "\n\n".join(f"## {title}\n\n{body.strip()}" for title, body in self.sections).strip()

    @property
    def words(self) -> int:
        return len(self.markdown.split())


def strip_reasoning(text: str) -> str:
    """Remove leaked reasoning: closed `<think>` blocks, and an unclosed one up to the answer."""
    out = _THINK.sub("", text)
    low = out.lower()
    start = low.find("<think>")
    if start != -1:
        m = _HEADLINE.search(out, start) or _REVIEW.search(out, start)
        out = out[:start] + (out[m.start():] if m else "")
    return out.replace("</think>", "")


def parse_reply(text: str, *, refine: bool = False) -> ProofDoc:
    raw = strip_reasoning(text or "").strip()
    m = _FENCE.match(raw)
    if m:
        raw = m.group(1).strip()
    problems: list[str] = []
    warnings: list[str] = []
    review = None
    heading_headline: str | None = None
    rv = _REVIEW.search(raw)
    if rv:
        head = _HEADLINE.search(raw, rv.end())
        nxt = [x.start() for x in _H2.finditer(raw, rv.end()) if section_for(x.group(1))]
        end = min([p for p in [head.start() if head else None, nxt[0] if nxt else None] if p is not None], default=len(raw))
        review = raw[rv.end():end].strip()
        tail = list(_H2.finditer(review))
        if tail and not section_for(tail[-1].group(1)) and not review[tail[-1].end():].strip():
            # "## The headline sentence" right before the first section: the headline, not review text
            heading_headline = tail[-1].group(1).strip()
            review = review[:tail[-1].start()].strip()
        raw = (raw[:rv.start()] + raw[end:]).strip()
    elif refine:
        warnings.append("the refine reply had no ## Review notes")
    hm = _HEADLINE.search(raw)
    headline = hm.group(1).strip().strip("*").strip() if hm else None
    if hm:
        raw = (raw[:hm.start()] + raw[hm.end():]).strip()
    else:
        first = _H2.search(raw)
        lead = raw[: first.start()].strip() if first else ""
        nxt = _H2.search(raw, first.end()) if first else None
        stray = raw[first.end(): nxt.start()].strip() if first and nxt else ""
        later = [section_for(h.group(1)) for h in _H2.finditer(raw, first.end())] if first else []
        if first and not section_for(first.group(1)) and nxt and section_for(nxt.group(1)) and not lead and \
                not stray and len(first.group(1).split()) <= 25:  # "## The headline sentence", then the sections
            heading_headline = first.group(1).strip()
            raw = raw[nxt.start():]
        if heading_headline and len(heading_headline.split()) <= 25:
            headline = heading_headline.strip("*").strip()
            warnings.append("the headline came as a heading, without its HEADLINE: label")
        elif lead and "\n" not in lead and len(lead.split()) <= 25 and not lead.lstrip("*# ").upper().startswith("HEADLINE"):
            # a lone first line is the headline
            headline = lead.lstrip("#").strip().strip("*").strip()
            raw = raw[first.start():] if first else raw
            warnings.append("the headline came without its HEADLINE: label")
        elif first and nxt and not lead and section_for(first.group(1)) in later and stray and "\n" not in stray \
                and len(stray.split()) <= 25:  # "## Main theorem…" over the headline, then all four sections
            headline = stray.strip("*").strip()
            raw = raw[nxt.start():]
            warnings.append("the headline came under a stray section heading, without its HEADLINE: label")
        else:
            problems.append("no HEADLINE: line")

    found: dict[str, list[str]] = {}
    order: list[str] = []
    current: str | None = None
    preamble: list[str] = []
    pos = 0
    for h in _H2.finditer(raw):
        chunk = raw[pos:h.start()]
        (found.setdefault(current, []) if current else preamble).append(chunk)
        title = h.group(1).strip()
        canon = section_for(title)
        if canon is not None:
            if canon in found:
                warnings.append(f"section {canon!r} appeared twice; the parts were joined")
            current = canon
            found.setdefault(canon, [])
            if canon not in order:
                order.append(canon)
        elif current is not None:
            found[current].append(f"### {title}\n")  # an extra heading becomes a sub-heading of its section
            warnings.append(f"extra heading {title!r} kept as a sub-heading")
        else:
            preamble.append(f"### {title}\n")
        pos = h.end()
    tail = raw[pos:]
    (found.setdefault(current, []) if current else preamble).append(tail)
    if "".join(preamble).strip():
        warnings.append("text before the first section was dropped")
    sections: list[tuple[str, str]] = []
    for title in SECTIONS:
        if title not in found:
            problems.append(f"missing section {title!r}")
            continue
        body = "".join(found[title]).strip()
        if not body:
            problems.append(f"section {title!r} is empty")
        sections.append((title, body))
    if [t for t in order if t in SECTIONS] != [t for t in SECTIONS if t in order]:
        warnings.append("sections were out of order; stored in the standard order")
    return ProofDoc(headline=headline, sections=sections, review=review, problems=problems, warnings=warnings)
