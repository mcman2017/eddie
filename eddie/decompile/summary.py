"""The 20-step summary: the whole proof as one human-readable progression, one step per chapter.

It is written from the chapters themselves (each shown version's headline, goal section and main
statements) plus the chapters each one builds on, as the cone measured them (names only, never
counts). Each step must say which earlier (or, where the cone says so, later) chapters it uses, and
those must be chapters it really builds on. The closing outlook may say only what the final theorems
state and which areas the chapters join; a check refuses talk of reception, predictions or prizes.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from eddie.decompile.checks import BANNED, LABEL, TELEMETRY, TRIVIAL_WRONG, KatexChecker
from eddie.decompile.latex import blocks, excerpt, math_segments, prose_text, split_math
from eddie.decompile.parse import SECTIONS as CHAPTER_SECTIONS
from eddie.decompile.parse import strip_reasoning
from eddie.decompile.prompts import FORMATTING
from eddie.decompile.store import row_sha
from eddie.decompile.tags import TAG
from eddie.planner.chapters import ACT, TIER_LABEL, short_title

MARKER = "EDDIE-DECOMPILE-SUMMARY"
SUMMARY_VERSION = "su1"
ARC, OUTLOOK = "The arc", "Where the reduction leads"
ARC_WORDS, STEP_WORDS, OUTLOOK_WORDS = (120, 340), (25, 140), (60, 240)  # hard bounds (the prompt asks for less)
GOAL_CHARS, STATEMENT_CHARS = 1_200, 700
RECEPTION = re.compile(r"\b(mathematicians?|communit(?:y|ies)|accept(?:ed|ance)|acclaim\w*|breakthroughs?|revolution\w*|"
                       r"historic\w*|landmark|first (?:formal |complete |ever )?proof|prizes?|fields medal|clay institute|"
                       r"celebrated|controvers\w*)\b", re.I)
HYPOTHESIS_WORDS = ("primitive",)  # words that each add a hypothesis (see checks.HYPOTHESIS_WORDS)
STEP_HEAD = re.compile(r"^##[ \t]+Step[ \t]+(\d+)[ \t]*(?:[·:.\-–—][ \t]*)?(?:Chapter[ \t]+(\d+))?[ \t]*:?[ \t]*(.*?)[ \t]*$",
                       re.I | re.M)
USES = re.compile(r"^[ \t]*\**[ \t]*Uses[ \t]*:\**[ \t]*(.*?)[ \t]*$", re.I | re.M)


@dataclass
class StepInput:
    chapter: int
    slug: str
    title: str
    act: str
    builds_on: list[tuple[int, str]]
    headline: str | None
    goal: str
    statements: str
    names: list[str]
    origin: dict[str, Any] = field(default_factory=dict)


def _sections(md: str) -> dict[str, str]:
    heads = list(re.finditer(r"^##[ \t]+(.+?)[ \t]*$", md, re.M))
    return {h.group(1).strip(): md[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(md)].strip()
            for i, h in enumerate(heads)}


def _clip(text: str, n: int) -> str:
    text = text.strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    return cut[: cut.rfind("\n\n")] if "\n\n" in cut[n // 2:] else cut.rsplit(" ", 1)[0] + " …"


def gather(facts: list[dict[str, Any]], shown: dict[str, dict[str, Any]], atlas: dict[str, str | None]) -> list[StepInput]:
    """One input per chapter, in chapter order: the shown proof version when there is one, else the
    atlas chapter's (Day 3, Ember) headline with the cone's theorem names."""
    out = []
    for f in facts:
        row = shown.get(f["slug"])
        builds = [(n["chapter"], short_title(n["title"])) for n in f["builds_on"]]
        act = f"{ACT.get(f['tier'], '')} · {TIER_LABEL.get(f['tier'], f['tier'])}"
        if row is not None:
            secs = _sections(row["proof_md"])
            goal = _clip(secs.get(CHAPTER_SECTIONS[0], ""), GOAL_CHARS)
            main = secs.get(CHAPTER_SECTIONS[3], "")
            stmts = [b for b in blocks(main) if LABEL.match(b)][:2]
            statements = "\n\n".join(_clip(b, STATEMENT_CHARS) for b in stmts)
            names = list(dict.fromkeys(TAG.findall(f"{goal}\n{statements}")))
            origin = {"kind": "proof", "version": row["version"], "sha": row_sha(row), "source": row["source"]}
            headline = row["headline"]
        else:
            goal, statements = "", ""
            names = [t["full_name"] for t in f["final_theorems"][:3]] + [b["full_name"] for b in f["bottlenecks"][:1]]
            headline = atlas.get(f["slug"])
            origin = {"kind": "atlas" if headline else "structure"}
        out.append(StepInput(chapter=f["chapter"], slug=f["slug"], title=short_title(f["title"]), act=act, builds_on=builds,
                             headline=headline, goal=goal, statements=statements, names=names, origin=origin))
    return out


def inputs_sha(inputs: list[StepInput], mainline: dict[str, Any] | None = None) -> str:
    items: list[Any] = [asdict(i) for i in inputs]
    if mainline is not None:  # a summary without a main line keeps the hash it always had
        items.append({"mainline": mainline})
    data = json.dumps(items, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def mainline_input(row: dict[str, Any], roles: dict[str, str]) -> dict[str, Any]:
    """What the summary (and its audit) read of the main line: the shown version's headline and goal, with tags as
    plain names (a summary step tags only its own chapter's names), and each chapter's place on the line."""
    goal = _clip(_sections(row["proof_md"]).get(CHAPTER_SECTIONS[0], ""), GOAL_CHARS * 2)
    plain = re.sub(r"\[\[lean:([^\]\s]+)\]\]", lambda m: f"`{m.group(1)}`", goal)
    return {"headline": row["headline"], "goal": plain, "roles": {k: roles[k] for k in sorted(roles, key=int)},
            "origin": {"kind": "mainline", "version": row["version"], "sha": row_sha(row), "source": row["source"]}}


def mainline_text(ml: dict[str, Any]) -> str:
    lines = ["MAIN LINE (the chain of results that carries the proof; it was written and checked as its own part of "
             "the book)", f"HEADLINE: {ml['headline'] or '(none)'}", f"GOAL:\n{ml['goal']}", "EACH CHAPTER'S PLACE:"]
    lines += [f"- {v}" for v in ml["roles"].values()]
    return "\n".join(lines)


def allowed_names(inputs: list[StepInput]) -> set[str]:
    return {n for i in inputs for n in i.names}


MAINLINE_RULE = """
6. The MAIN LINE is the backbone of the story. The arc follows it: where the chain of theta lifts and the ceiling enter, how Landau's step turns the ceiling into nonvanishing, where the two branches meet, and how the line ends at the Riemann hypothesis. A step whose chapter EACH CHAPTER'S PLACE puts on the main line says, in one clause, what that chapter contributes to the line. Say nothing about the main line that its text does not say, and tag only names in the NAMES YOU MAY TAG list."""


def instructions(n: int, *, mainline: bool = False) -> str:
    return _instructions(n).replace("\n\n{FORMATTING_MARK}", MAINLINE_RULE + "\n\n" if mainline else "\n\n") \
        .replace("{FORMATTING_MARK}", "")


def _instructions(n: int) -> str:
    return f"""{MARKER} {SUMMARY_VERSION} · summary

You write the opening summary of a book that explains a formally verified Lean 4 proof of the Riemann hypothesis, in {n} chapters. You get, for each chapter, its number, act and title, its headline, its goal section, its main statements, and the chapters it builds on. Write the whole proof as one human-readable progression of {n} steps, one per chapter and in chapter order, so a reader sees the big arc and how each step builds on the others.

Rules (these override everything else):
1. Say only what the chapter material says. Every mathematical claim comes from a chapter's headline, goal or statements; never add a result, a hypothesis or a consequence. Keep each statement's conditions as the material gives them.
2. Each step has 40 to 110 words: what the chapter establishes, in words and, where it helps, in symbols, and how it relates to the steps it uses. It ends with a line "Uses: Chapter a, Chapter b" naming only chapters from that chapter's BUILDS ON list (a later chapter is allowed when listed there), or "Uses: none".
3. The arc ({ARC_WORDS[0] + 30} to {ARC_WORDS[1] - 40} words) tells the whole story in plain words: where the proof starts, the main reduction, and how it ends at the final theorem.
4. The closing section "{OUTLOOK}" (80 to 200 words) says only what the final theorems state and which areas of mathematics the chapters join on the way. It claims no consequence the chapters do not state, predicts nothing, and says nothing about how anyone has received the proof.
5. Tags [[lean:FullName]] only for names in the NAMES YOU MAY TAG list, at most two per step. Trivial zeros are $-2(n+1)$ for $n \\in \\mathbb{{N}}$, never $-2n$. Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company.

{{FORMATTING_MARK}}{FORMATTING}

Output format (exactly this, with nothing before or after):
TITLE: <at most 12 words>

## {ARC}
<the arc>

## Step 1 · Chapter 1: <the chapter's short title>
<the step>
Uses: none

(one block like that per chapter, Step 1 to Step {n}, in order)

## {OUTLOOK}
<the outlook>"""


def fingerprint(n: int, *, mainline: bool = False) -> str:
    return hashlib.sha256(f"{SUMMARY_VERSION}\0{instructions(n, mainline=mainline)}".encode()).hexdigest()[:10]


def summary_input(inputs: list[StepInput], mainline: dict[str, Any] | None = None) -> str:
    lines = [f"BOOK: {len(inputs)} chapters, in the order the proof is built.", ""]
    if mainline is not None:
        lines += [mainline_text(mainline), ""]
    for i in inputs:
        lines.append(f"CHAPTER {i.chapter} of {len(inputs)} · {i.act} · {i.title}")
        lines.append(f"HEADLINE: {i.headline or '(none yet)'}")
        if i.goal:
            lines.append(f"GOAL:\n{i.goal}")
        if i.statements:
            lines.append(f"MAIN STATEMENTS:\n{i.statements}")
        elif i.names:
            lines.append("ITS KEY THEOREMS (names only): " + ", ".join(i.names))
        lines.append("BUILDS ON: " + ("; ".join(f"Chapter {c} ({t})" for c, t in i.builds_on) or "nothing"))
        lines.append("")
    lines.append("NAMES YOU MAY TAG: " + ", ".join(sorted(allowed_names(inputs))))
    lines.append("")
    lines.append("Write the summary now.")
    return "\n".join(lines)


@dataclass
class SummaryDoc:
    title: str | None
    arc_md: str
    steps: list[dict[str, Any]]
    outlook_md: str
    review: str | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def markdown(self) -> str:
        parts = [f"## {ARC}\n\n{self.arc_md}"]
        for s in self.steps:
            uses = ", ".join(f"Chapter {u}" for u in s["uses"]) or "none"
            parts.append(f"## Step {s['step']} · Chapter {s['chapter']}: {s['title']}\n\n{s['text_md']}\nUses: {uses}")
        parts.append(f"## {OUTLOOK}\n\n{self.outlook_md}")
        return "\n\n".join(parts)


def _uses(raw: str) -> list[int]:
    if re.fullmatch(r"\s*(none|nothing|—|-)?\s*\.?\s*", raw, re.I):
        return []
    return [int(x) for x in re.findall(r"\d+", raw)]


def parse_summary(text: str) -> SummaryDoc:
    raw = strip_reasoning(text or "").strip()
    review = None
    rv = re.search(r"^##[ \t]+Review\b.*$", raw, re.I | re.M)
    if rv:
        nxt = re.search(r"^[ \t]*\**[ \t]*TITLE[ \t]*:", raw[rv.end():], re.I | re.M)
        end = rv.end() + nxt.start() if nxt else len(raw)
        review = raw[rv.end():end].strip()
        raw = (raw[:rv.start()] + raw[end:]).strip()
    tm = re.search(r"^[ \t]*\**[ \t]*TITLE[ \t]*:\**[ \t]*(.+?)[ \t]*$", raw, re.I | re.M)
    doc = SummaryDoc(title=tm.group(1).strip().strip("*").strip() if tm else None, arc_md="", steps=[], outlook_md="",
                     review=review)
    if tm is None:
        doc.problems.append("no TITLE: line")
    heads = list(re.finditer(r"^##[ \t]+(.+?)[ \t]*$", raw, re.M))
    for i, h in enumerate(heads):
        body = raw[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(raw)].strip()
        title = h.group(1).strip()
        sm = STEP_HEAD.match(raw, h.start())
        if sm and sm.end() <= h.end():
            um = list(USES.finditer(body))
            uses = _uses(um[-1].group(1)) if um else None
            text_md = (body[: um[-1].start()] + body[um[-1].end():]).strip() if um else body
            doc.steps.append({"step": int(sm.group(1)), "chapter": int(sm.group(2) or sm.group(1)),
                              "title": sm.group(3).strip().strip("*").strip(), "text_md": text_md,
                              "uses": uses if uses is not None else []})
            if uses is None:
                doc.problems.append(f"step {sm.group(1)} has no 'Uses:' line")
        elif title.lower().startswith(ARC.lower()) or title.lower() == "arc":
            doc.arc_md = body
        elif "reduction leads" in title.lower() or "where" in title.lower() and "leads" in title.lower():
            doc.outlook_md = body
        else:
            doc.warnings.append(f"extra heading {title!r} dropped")
    if not doc.arc_md:
        doc.problems.append(f"missing section {ARC!r}")
    if not doc.outlook_md:
        doc.problems.append(f"missing section {OUTLOOK!r}")
    return doc


def _words(md: str) -> int:
    return len(prose_text(TAG.sub(" ", md)).split())


def check_summary(doc: SummaryDoc, inputs: list[StepInput], *, katex: KatexChecker | None,
                  require_katex: bool = True) -> SummaryDoc:
    n = len(inputs)
    by_chapter = {i.chapter: i for i in inputs}
    got = [s["step"] for s in doc.steps]
    if got != list(range(1, n + 1)):
        doc.problems.append(f"the steps must be Step 1 to Step {n} in order (got {got[:6]}{'…' if len(got) > 6 else ''})")
    for s in doc.steps:
        if s["chapter"] != s["step"]:
            doc.problems.append(f"step {s['step']} names chapter {s['chapter']}: step k is chapter k")
        inp = by_chapter.get(s["chapter"])
        if inp is None:
            continue
        s["title"] = inp.title  # the chapter's own title, whatever the reply wrote
        lo, hi = STEP_WORDS
        w = _words(s["text_md"])
        if not lo <= w <= hi:
            doc.problems.append(f"step {s['step']} has {w} words (it needs {lo} to {hi})")
        allowed = {c for c, _ in inp.builds_on}
        bad = [u for u in s["uses"] if u not in allowed]
        if bad:
            doc.problems.append(f"step {s['step']} says it uses chapter {bad[0]}, which chapter {s['chapter']} does not build on "
                                f"(it builds on {', '.join(str(c) for c in sorted(allowed)) or 'nothing'})")
    for label, md, (lo, hi) in ((ARC, doc.arc_md, ARC_WORDS), (OUTLOOK, doc.outlook_md, OUTLOOK_WORDS)):
        w = _words(md)
        if md and not lo <= w <= hi:
            doc.problems.append(f"{label!r} has {w} words (it needs {lo} to {hi})")
    # a hypothesis word the chapter material never uses (the slip chapters are checked for, carried upward)
    material = {i.chapter: f"{i.headline or ''}\n{i.goal}\n{i.statements}".lower() for i in inputs}
    for s in doc.steps:
        text = prose_text(s["text_md"]).lower()
        for word in HYPOTHESIS_WORDS:
            if re.search(rf"\b{word}\b", text) and word not in material.get(s["chapter"], ""):
                doc.problems.append(f"step {s['step']} says {word!r}, which chapter {s['chapter']}'s material never says")
    every = "\n".join(material.values())
    for label, md in ((ARC, doc.arc_md), (OUTLOOK, doc.outlook_md)):
        for word in HYPOTHESIS_WORDS:
            if re.search(rf"\b{word}\b", prose_text(md).lower()) and word not in every:
                doc.problems.append(f"{label!r} says {word!r}, which no chapter's material says")
    hit = RECEPTION.search(prose_text(doc.outlook_md))
    if hit:
        doc.problems.append(f"the outlook says {hit.group(0)!r}: it may say only what the theorems state and which areas "
                            "the chapters join, nothing about reception, predictions or prizes")
    md = doc.markdown
    formulas, math_problems = math_segments(md)
    doc.problems += math_problems
    doc.stats["formulas"] = len(formulas)
    if katex is not None:
        for i, msg in katex.check([(f.text, f.kind == "display") for f in formulas]):
            doc.problems.append(f"KaTeX cannot render {excerpt(formulas[i].text)!r}: {msg}")
    elif require_katex:
        doc.problems.append("the KaTeX check did not run (install web dependencies: npm --prefix web install)")
    allowed_tags = allowed_names(inputs)
    for t in sorted(set(TAG.findall(md))):
        if t not in allowed_tags:
            doc.problems.append(f"[[lean:{t}]] is not one of the names given")
    for block in blocks(md):
        if TRIVIAL_WRONG.search(prose_text(block)) or any(TRIVIAL_WRONG.search(x.text) for x in split_math(block)
                                                          if x.kind in ("inline", "display")):
            doc.problems.append(f"{excerpt(block, 60)!r} writes the trivial zeros as -2n; they are -2(n+1) for n in N")
            break
    prose = prose_text(md)
    for pattern, what in TELEMETRY:
        hit = pattern.search(prose)
        if hit:
            doc.problems.append(f"graph statistics in the summary ({what}: {hit.group(0)!r})")
    for text in (md, doc.title or ""):
        hit = BANNED.search(text)
        if hit:
            doc.problems.append(f"the word {hit.group(0)!r} may not appear")
            break
    doc.stats["words"] = _words(md)
    doc.stats["steps"] = len(doc.steps)
    doc.problems = list(dict.fromkeys(doc.problems))
    return doc


def as_markdown(row: dict[str, Any]) -> str:
    """A stored summary as the text a fix round revises and R3 reads."""
    steps = row["steps"] if isinstance(row["steps"], list) else json.loads(row["steps"] or "[]")
    doc = SummaryDoc(title=row.get("title"), arc_md=row.get("arc_md") or "", steps=steps, outlook_md=row.get("outlook_md") or "")
    return f"TITLE: {row.get('title') or ''}\n\n{doc.markdown}"


def fix_input(base: str, row: dict[str, Any], findings: list[str]) -> str:
    return (base.rsplit("Write the summary now.", 1)[0] + f"YOUR CURRENT SUMMARY (version {row['version']})\n\n"
            f"{as_markdown(row)}\n\nR3 FOUND THESE PROBLEMS (fix every one; keep everything else that is right):\n"
            + "\n".join(f"- {f}" for f in findings) + "\n\nWrite the corrected summary now, in the same format.")
