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

from eddie.decompile.checks import (
    BANNED,
    LABEL,
    NOTE_NAMES,
    TELEMETRY,
    TRIVIAL_WRONG,
    WORDING,
    KatexChecker,
    milestone_wording,
    overclaims,
)
from eddie.decompile.checks import HYPOTHESIS_WORDS as CHAPTER_HYPOTHESES
from eddie.decompile.latex import blocks, excerpt, math_segments, prose_text, split_math
from eddie.decompile.parse import SECTIONS as CHAPTER_SECTIONS
from eddie.decompile.parse import strip_reasoning
from eddie.decompile.prompts import FORMATTING
from eddie.decompile.store import row_sha
from eddie.decompile.tags import TAG
from eddie.planner.chapters import ACT, TIER_LABEL, short_title

MARKER = "EDDIE-DECOMPILE-SUMMARY"
SUMMARY_VERSION = "su1"
SUMMARY_V3 = "su2"  # book v3: the overview, a key formula and an intuition per step, and the horizon
ARC, OUTLOOK = "The arc", "Where the reduction leads"
OVERVIEW, HORIZON = "How the proof works", "What the archive formalizes along the way"
ARC_WORDS, STEP_WORDS, OUTLOOK_WORDS = (120, 340), (25, 140), (60, 240)  # hard bounds (the prompt asks for less)
OVERVIEW_WORDS, HORIZON_WORDS, INTUITION_WORDS = (100, 430), (60, 280), (6, 60)
STEP_WORDS_V3 = (25, 160)  # a book-v3 step may also name a milestone or two
NOVELTY = re.compile(r"\b(new mathematics|novel\w*|for the first time|first time|ground-?breaking|unprecedented|"
                     r"never before|remarkabl\w*|stunning|astonishing)\b", re.I)
MILESTONE_REF = re.compile(r"\bmilestones?\s+((?:\d{1,2}(?:\s*(?:,|and|&|or)\s*)?)+)", re.I)
INTUITION = re.compile(r"^[ \t]*\**[ \t]*Intuition[ \t]*:\**[ \t]*(.*?)[ \t]*$", re.I | re.M)
KEY_FORMULA = re.compile(r"^[ \t]*\**[ \t]*Key formula[ \t]*:\**[ \t]*", re.I | re.M)
GOAL_CHARS, STATEMENT_CHARS = 1_200, 700
RECEPTION = re.compile(r"\b(mathematicians?|communit(?:y|ies)|accept(?:ed|ance)|acclaim\w*|breakthroughs?|revolution\w*|"
                       r"historic\w*|landmark|first (?:formal |complete |ever )?proof|prizes?|fields medal|clay institute|"
                       r"celebrated|controvers\w*)\b", re.I)
HYPOTHESIS_WORDS = {w: said for w, said, _ in CHAPTER_HYPOTHESES}  # word -> how prose says it (checks.HYPOTHESIS_WORDS)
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


def inputs_sha(inputs: list[StepInput], mainline: dict[str, Any] | None = None,
               remark: dict[str, Any] | None = None) -> str:
    items: list[Any] = [asdict(i) for i in inputs]
    if mainline is not None:  # a summary without a main line keeps the hash it always had
        items.append({"mainline": mainline})
    if remark is not None:  # nor does one written without the remark crosswalk (book v3 only)
        items.append({"remark": remark.get("sha")})
    data = json.dumps(items, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def remark_view(cw: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the book-v3 summary reads of the remark crosswalk: the idea (attributed motivation only), every
    milestone with its status and chapters, and the anchors with their statements (no counts, no bodies)."""
    if not cw:
        return None
    ms = []
    for m in cw.get("milestones", []):
        ms.append({"n": m["n"], "title": m["title"], "gist": m["gist"], "status": m["status"],
                   "chapters": m["chapters"], "absent": m.get("absent"),
                   "anchors": [{k: a[k] for k in ("name", "chapter", "status", "gloss", "statement")}
                               for a in m.get("anchors", [])]})
    by_chapter = {int(k): [x["n"] for x in v.get("milestones", [])] for k, v in cw.get("chapters", {}).items()}
    status_here = {int(k): {x["n"]: x["status"] for x in v.get("milestones", [])} for k, v in cw.get("chapters", {}).items()}
    return {"sha": cw.get("sha"), "idea": cw.get("idea", ""), "milestones": ms, "by_chapter": by_chapter,
            "status_here": status_here}


def remark_text(view: dict[str, Any]) -> str:
    lines = ["THE AUTHOR'S REMARK (a 4-page note by the archive's author, paraphrased: motivation and orientation, "
             "never a claim about the Lean; attribute it, e.g. \"Alpöge's note describes …\")",
             f"IDEA: {view['idea']}",
             "ITS 20 MILESTONES, CHECKED AGAINST THE LEAN (status: exact = a Lean statement says it; named = "
             "declarations are named for it; related = related machinery; not named = no declaration names it; "
             "outside the cone = in the archive but unused by the final theorems):"]
    for m in view["milestones"]:
        where = f"; chapters {', '.join(str(c) for c in m['chapters'])}" if m["chapters"] else ""
        lines.append(f"- Milestone {m['n']} · {m['title']} ({m['status']}{where}): {m['gist']}"
                     + (f" {m['absent']}" if m.get("absent") else ""))
        for a in m["anchors"]:
            lines.append(f"  - {a['status']}, chapter {a['chapter']}: [[lean:{a['name']}]] ({a['gloss']}): {a['statement']}")
    return "\n".join(lines)


def remark_names(view: dict[str, Any] | None) -> set[str]:
    return {a["name"] for m in (view or {}).get("milestones", []) for a in m["anchors"]}


def remark_chapter_names(view: dict[str, Any] | None, chapter: int) -> set[str]:
    return {a["name"] for m in (view or {}).get("milestones", []) for a in m["anchors"] if a["chapter"] == chapter}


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


def allowed_names(inputs: list[StepInput], remark: dict[str, Any] | None = None) -> set[str]:
    return {n for i in inputs for n in i.names} | remark_names(remark)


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


def instructions_v3(n: int) -> str:
    return f"""{MARKER} {SUMMARY_V3} · summary

You write the opening summary of a book that explains a formally verified Lean 4 proof of the Riemann hypothesis, in {n} chapters, for a mathematician and a smart engineer. You get, for each chapter, its number, act and title, its headline, its goal section, its main statements, the chapters it builds on and the remark's milestones it carries; the MAIN LINE (the chain of results that carries the proof); and THE AUTHOR'S REMARK, a paraphrase of the archive author's note with its 20 milestones checked against the Lean. Write the proof as one progression of {n} steps, one per chapter, in chapter order.

Rules (these override everything else):
1. Say only what the material says. Every mathematical claim comes from a chapter's headline, goal or statements, the main line, or an anchor statement in the remark section; never add a result, a hypothesis or a consequence. Keep each statement's conditions as the material gives them. The remark's IDEA and its milestones' wording are the author's motivation: attribute them ("Alpöge's note describes …") and never present them as statements of the Lean.
2. "{OVERVIEW}" (180 to 320 words) explains the central idea for a reader who has not seen the Lean: why Stepanov's argument over function fields uses multiplicity, why whole numbers have no derivatives to give it, how the note proposes to produce multiplicity with a chain of theta lifts about the square root of the sum's length, and then the route the Lean takes, link by link along the MAIN LINE, to the Riemann hypothesis. Use KaTeX for the two or three formulas that carry the idea, and tag each Lean result you name.
3. Each step has, in this order: a line "Intuition: …" (one or two sentences, at most 50 words: the step's role in the proof and why the proof needs it); a line "Key formula: $$…$$ [[lean:FullName]]" (one display formula that renders, faithfully and without additions, the statement of the tagged declaration, which must be one of this chapter's names in the NAMES YOU MAY TAG list); then the step itself (40 to 110 words: what the chapter establishes, in words and symbols, and how it relates to the steps it uses); then a line "Uses: Chapter a, Chapter b" naming only chapters from its BUILDS ON list, or "Uses: none".
4. Name at most two milestones of the note in a step ("milestone 9 of the note"), the strongest ones its chapter lists, each worded by its status in THIS chapter as THE REMARK'S MILESTONES HERE gives it: exact: "states"; named: "is the archive's version of"; related: "is related to". Milestones are plain words, never in [[…]] brackets.
5. "{HORIZON}" (80 to 200 words) lists what the cone formalizes along the way, in two short paragraphs: the devices of this argument on the main line, and the classical theorems formalized on the way (only anchors whose status is exact or named), each with its tag. No novelty or reception words ("new", "first", "breakthrough" and the like) and nothing about how anyone has received the proof.
6. The closing section "{OUTLOOK}" (80 to 200 words) says only what the final theorems state and which areas of mathematics the chapters join. It claims no consequence the chapters do not state, predicts nothing, and says nothing about how anyone has received the proof.
7. Tags [[lean:FullName]] only for names in the NAMES YOU MAY TAG list, at most two per step besides the key formula's. Trivial zeros are $-2(n+1)$ for $n \\in \\mathbb{{N}}$, never $-2n$. Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company, or any person, date or footnote of the note.

{FORMATTING}

Output format (exactly this, with nothing before or after):
TITLE: <at most 12 words>

## {OVERVIEW}
<the overview>

## Step 1 · Chapter 1: <the chapter's short title>
Intuition: <one or two sentences>
Key formula: $$<one formula>$$ [[lean:FullName]]
<the step>
Uses: none

(one block like that per chapter, Step 1 to Step {n}, in order)

## {HORIZON}
<the horizon>

## {OUTLOOK}
<the outlook>"""


def fingerprint(n: int, *, mainline: bool = False, remark: bool = False) -> str:
    if remark:
        return hashlib.sha256(f"{SUMMARY_V3}\0{instructions_v3(n)}".encode()).hexdigest()[:10]
    return hashlib.sha256(f"{SUMMARY_VERSION}\0{instructions(n, mainline=mainline)}".encode()).hexdigest()[:10]


def summary_input(inputs: list[StepInput], mainline: dict[str, Any] | None = None,
                  remark: dict[str, Any] | None = None) -> str:
    lines = [f"BOOK: {len(inputs)} chapters, in the order the proof is built.", ""]
    if mainline is not None:
        lines += [mainline_text(mainline), ""]
    if remark is not None:
        lines += [remark_text(remark), ""]
    titles = {m["n"]: m for m in (remark or {}).get("milestones", [])}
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
        if remark is not None:
            carried = remark.get("by_chapter", {}).get(i.chapter) or []
            here = remark.get("status_here", {}).get(i.chapter, {})
            lines.append("THE REMARK'S MILESTONES HERE (with this chapter's own status): " + ("; ".join(
                f"{k} ({titles[k]['title']}; {here.get(k, titles[k]['status'])} here: say "
                f"\"{WORDING[here.get(k, titles[k]['status'])]}\")" for k in carried if k in titles)
                or "none (do not mention the remark)"))
            own = sorted(set(i.names) | remark_chapter_names(remark, i.chapter))
            lines.append("THIS CHAPTER'S NAMES (for its key formula): " + ", ".join(own))
        lines.append("")
    lines.append("NAMES YOU MAY TAG: " + ", ".join(sorted(allowed_names(inputs, remark))))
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
    horizon_md: str = ""
    v3: bool = False  # book v3: arc_md is the overview, steps carry an intuition and a key formula, a horizon

    @property
    def markdown(self) -> str:
        parts = [f"## {OVERVIEW if self.v3 else ARC}\n\n{self.arc_md}"]
        for s in self.steps:
            uses = ", ".join(f"Chapter {u}" for u in s["uses"]) or "none"
            head = f"## Step {s['step']} · Chapter {s['chapter']}: {s['title']}\n\n"
            extra = ""
            if self.v3:
                if s.get("intuition_md"):
                    extra += f"Intuition: {s['intuition_md']}\n"
                if s.get("key_tex"):
                    ref = f" [[lean:{s['key_ref']}]]" if s.get("key_ref") else ""
                    extra += f"Key formula: $${s['key_tex']}$${ref}\n"
            parts.append(f"{head}{extra}{s['text_md']}\nUses: {uses}")
        if self.v3:
            parts.append(f"## {HORIZON}\n\n{self.horizon_md}")
        parts.append(f"## {OUTLOOK}\n\n{self.outlook_md}")
        return "\n\n".join(parts)


def _split_step(body: str) -> tuple[str, str | None, str | None, str | None]:
    """A book-v3 step body -> (text, intuition, key formula's TeX, key formula's tag). The labelled lines may come in
    either order; the formula is the first $$…$$ (or $…$) after "Key formula:", the tag the first one after it."""
    intuition = key_tex = key_ref = None
    km = KEY_FORMULA.search(body)
    if km:
        rest = body[km.end():]
        mm = re.match(r"\s*\$\$(.+?)\$\$", rest, re.S) or re.match(r"\s*\$(?!\$)(.+?)\$", rest, re.S)
        if mm:
            key_tex = " ".join(mm.group(1).split())
            end = km.end() + mm.end()
            tm = re.match(r"[ \t]*(?:\n[ \t]*)?\[\[lean:([^\]\s]+)\]\]", body[end:])
            if tm:
                key_ref = tm.group(1)
                end += tm.end()
            line_end = body.find("\n", end)
            body = body[:km.start()] + ("" if line_end < 0 else body[line_end + 1:])
        else:
            line_end = body.find("\n", km.end())
            body = body[:km.start()] + ("" if line_end < 0 else body[line_end + 1:])
    im = INTUITION.search(body)
    if im:
        intuition = im.group(1).strip() or None
        body = body[:im.start()] + body[im.end():].lstrip("\n")
    return body.strip(), intuition, key_tex, key_ref


def _uses(raw: str) -> list[int]:
    if re.fullmatch(r"\s*(none|nothing|—|-)?\s*\.?\s*", raw, re.I):
        return []
    return [int(x) for x in re.findall(r"\d+", raw)]


def parse_summary(text: str, *, v3: bool = False) -> SummaryDoc:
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
                     review=review, v3=v3)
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
            step = {"step": int(sm.group(1)), "chapter": int(sm.group(2) or sm.group(1)),
                    "title": sm.group(3).strip().strip("*").strip(), "text_md": text_md,
                    "uses": uses if uses is not None else []}
            if v3:
                step["text_md"], step["intuition_md"], step["key_tex"], step["key_ref"] = _split_step(text_md)
            doc.steps.append(step)
            if uses is None:
                doc.problems.append(f"step {sm.group(1)} has no 'Uses:' line")
        elif title.lower().startswith(ARC.lower()) or title.lower() == "arc" or \
                title.lower().startswith(OVERVIEW.lower()):
            doc.arc_md = body
        elif v3 and title.lower().startswith("what the archive formalizes"):
            doc.horizon_md = body
        elif "reduction leads" in title.lower() or "where" in title.lower() and "leads" in title.lower():
            doc.outlook_md = body
        else:
            doc.warnings.append(f"extra heading {title!r} dropped")
    if not doc.arc_md:
        doc.problems.append(f"missing section {OVERVIEW if v3 else ARC!r}")
    if v3 and not doc.horizon_md:
        doc.problems.append(f"missing section {HORIZON!r}")
    if not doc.outlook_md:
        doc.problems.append(f"missing section {OUTLOOK!r}")
    return doc


def _words(md: str) -> int:
    return len(prose_text(TAG.sub(" ", md)).split())


def _milestones_named(md: str) -> list[int]:
    out: list[int] = []
    for m in MILESTONE_REF.finditer(prose_text(md)):
        out += [int(x) for x in re.findall(r"\d{1,2}", m.group(1))]
    return out


def check_v3(doc: SummaryDoc, inputs: list[StepInput], remark: dict[str, Any] | None) -> None:
    """Book v3's own checks: each step's intuition and key formula, milestones named only where the chapter
    carries them, and a horizon and overview without novelty or reception words."""
    from eddie.decompile.latex import tex_problems

    by_chapter = {i.chapter: i for i in inputs}
    carried = (remark or {}).get("by_chapter", {})
    status = {m["n"]: m["status"] for m in (remark or {}).get("milestones", [])}
    lo, hi = INTUITION_WORDS
    for s in doc.steps:
        k = s["step"]
        it = s.get("intuition_md") or ""
        w = _words(it)
        if not it:
            doc.problems.append(f"step {k} has no 'Intuition:' line")
        elif not lo <= w <= hi:
            doc.problems.append(f"step {k}'s intuition has {w} words (it needs {lo} to {hi})")
        tex, ref = s.get("key_tex") or "", s.get("key_ref") or ""
        if not tex:
            doc.problems.append(f"step {k} has no 'Key formula: $$…$$ [[lean:…]]' line")
        else:
            for prob in tex_problems(tex):
                doc.problems.append(f"step {k}'s key formula: {prob}")
            inp = by_chapter.get(s["chapter"])
            own = (set(inp.names) if inp else set()) | remark_chapter_names(remark, s["chapter"])
            if not ref:
                doc.problems.append(f"step {k}'s key formula has no [[lean:…]] tag after it")
            elif ref not in own:
                doc.problems.append(f"step {k}'s key formula is tagged [[lean:{ref}]], which is not one of chapter "
                                    f"{s['chapter']}'s names")
        for n in _milestones_named(f"{it}\n{s['text_md']}"):
            if n not in (carried.get(s["chapter"]) or []):
                doc.problems.append(f"step {k} names milestone {n}, which chapter {s['chapter']} does not carry")
        here = (remark or {}).get("status_here", {}).get(s["chapter"], {})
        for n, said in milestone_wording(f"{it}\n{s['text_md']}"):
            if n in here and overclaims(said, here[n]):
                doc.problems.append(f"step {k} words milestone {n} as {said}, but chapter {s['chapter']}'s Lean is at most "
                                    f"{here[n]} for it: say \"{WORDING[here[n]]}\"")
    for label, md, (lo, hi) in ((OVERVIEW, doc.arc_md, OVERVIEW_WORDS), (HORIZON, doc.horizon_md, HORIZON_WORDS)):
        w = _words(md)
        if md and not lo <= w <= hi:
            doc.problems.append(f"{label!r} has {w} words (it needs {lo} to {hi})")
        for rx in (RECEPTION, NOVELTY):
            hit = rx.search(prose_text(md))
            if hit:
                doc.problems.append(f"{label!r} says {hit.group(0)!r}: say what the Lean states, with no novelty, "
                                    "reception or praise")
        hit = NOTE_NAMES.search(md)
        if hit:
            doc.problems.append(f"{label!r} says {hit.group(0)!r}, from the note's other pages: the book never repeats it")
        for n in _milestones_named(md):
            if n not in status:
                doc.problems.append(f"{label!r} names milestone {n}, which the remark does not have")
            elif label == HORIZON and status[n] not in ("exact", "named"):
                doc.problems.append(f"the horizon names milestone {n}, whose status is {status[n]}: only exact or named")


def check_summary(doc: SummaryDoc, inputs: list[StepInput], *, katex: KatexChecker | None,
                  require_katex: bool = True, remark: dict[str, Any] | None = None) -> SummaryDoc:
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
        lo, hi = STEP_WORDS_V3 if doc.v3 else STEP_WORDS
        w = _words(s["text_md"])
        if not lo <= w <= hi:
            doc.problems.append(f"step {s['step']} has {w} words (it needs {lo} to {hi})")
        allowed = {c for c, _ in inp.builds_on}
        bad = [u for u in s["uses"] if u not in allowed]
        if bad:
            doc.problems.append(f"step {s['step']} says it uses chapter {bad[0]}, which chapter {s['chapter']} does not build on "
                                f"(it builds on {', '.join(str(c) for c in sorted(allowed)) or 'nothing'})")
    if doc.v3:
        check_v3(doc, inputs, remark)
    for label, md, (lo, hi) in (((ARC, doc.arc_md, ARC_WORDS),) if not doc.v3 else ()) + \
            ((OUTLOOK, doc.outlook_md, OUTLOOK_WORDS),):
        w = _words(md)
        if md and not lo <= w <= hi:
            doc.problems.append(f"{label!r} has {w} words (it needs {lo} to {hi})")
    # a hypothesis word the chapter material never uses (the slip chapters are checked for, carried upward)
    material = {i.chapter: f"{i.headline or ''}\n{i.goal}\n{i.statements}".lower() for i in inputs}
    for s in doc.steps:
        text = prose_text(s["text_md"]).lower()
        for word, said in HYPOTHESIS_WORDS.items():
            if re.search(said, text, re.I) and word not in material.get(s["chapter"], ""):
                doc.problems.append(f"step {s['step']} says {word!r}, which chapter {s['chapter']}'s material never says")
    every = "\n".join(material.values())
    for label, md in ((ARC, doc.arc_md), (OUTLOOK, doc.outlook_md)):
        for word, said in HYPOTHESIS_WORDS.items():
            if re.search(said, prose_text(md), re.I) and word not in every:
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
    allowed_tags = allowed_names(inputs, remark)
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


def is_v3(row: dict[str, Any]) -> bool:
    return row.get("prompt_version") == SUMMARY_V3 or bool(row.get("horizon_md"))


def as_markdown(row: dict[str, Any]) -> str:
    """A stored summary as the text a fix round revises and R3 reads."""
    steps = row["steps"] if isinstance(row["steps"], list) else json.loads(row["steps"] or "[]")
    doc = SummaryDoc(title=row.get("title"), arc_md=row.get("arc_md") or "", steps=steps, outlook_md=row.get("outlook_md") or "",
                     horizon_md=row.get("horizon_md") or "", v3=is_v3(row))
    return f"TITLE: {row.get('title') or ''}\n\n{doc.markdown}"


def fix_input(base: str, row: dict[str, Any], findings: list[str]) -> str:
    return (base.rsplit("Write the summary now.", 1)[0] + f"YOUR CURRENT SUMMARY (version {row['version']})\n\n"
            f"{as_markdown(row)}\n\nR3 FOUND THESE PROBLEMS (fix every one; keep everything else that is right):\n"
            + "\n".join(f"- {f}" for f in findings) + "\n\nWrite the corrected summary now, in the same format.")
