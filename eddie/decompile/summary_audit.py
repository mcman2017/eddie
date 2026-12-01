"""R3's audit of the 20-step summary: every step against the material it was written from, and the arc and the
closing section against the main line and the chapters. Like a chapter audit, it rewrites nothing; a summary it
does not find faithful gets fix rounds (eddie/decompile/run.py), each re-audited.

The reply is plain Markdown (never JSON): a `VERDICT:` line, then one bullet per step, one for the arc and one
for the closing section.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from eddie.decompile.audit import VERDICT, _verdict
from eddie.decompile.checks import BANNED, TELEMETRY
from eddie.decompile.latex import prose_text
from eddie.decompile.parse import strip_reasoning
from eddie.decompile.tags import TAG

MARKER = "EDDIE-DECOMPILE-SUMMARY-AUDIT"
SUMMARY_AUDIT_VERSION = "sa1"
SUMMARY_AUDIT_V3 = "sa2"  # book v3: also the overview, each step's intuition and key formula, milestones, the horizon
MAX_WORDS = 700
HARD_WORDS = 1_400
ITEM = re.compile(r"^[ \t]*[-*][ \t]+\**[ \t]*(?P<ref>Step[ \t]+\d+|The arc|Arc|Outlook|Where the reduction leads|"
                  r"Overview|How the proof works|Horizon|What the archive formalizes(?: along the way)?)\**"
                  r"[ \t,:—–-]*\**(?P<verdict>faithful|needs[ _-]?fix|unfaithful)\**[ \t]*[:—–-]?[ \t]*(?P<note>.*)$",
                  re.I | re.M)


def instructions(n: int) -> str:
    return f"""{MARKER} {SUMMARY_AUDIT_VERSION} · summary audit

You are the referee of the opening summary of a book that explains a formally verified Lean 4 proof. You get the MATERIAL each step was written from (each chapter's headline, goal and main statements, and the chapters it builds on), the MAIN LINE when there is one, and the SUMMARY. Check the summary against the material, item by item:
- every step: each claim it makes about its chapter (what is assumed, what is concluded, every exception or side condition), and whether the chapters on its "Uses" line are ones the material says it builds on;
- the arc and the closing section: each claim about how the proof runs, against the main line and the chapters;
- whether an implication is presented as an equivalence, a hypothesis is dropped or added, or a result is credited to the wrong chapter.

Do not rewrite the summary. Think briefly: the findings belong in the notes. Output exactly this, with nothing before or after:
VERDICT: faithful | needs_fix | unfaithful

## Notes
- Step 1 faithful: <one line saying what you checked>
- Step 6 needs_fix: <exactly what differs from the material, and what the material says instead>
- Arc faithful: <one line>
- Outlook faithful: <one line>

Rules:
- One bullet for each of the {n} steps, one for the arc and one for the outlook. The verdict must agree with the bullets.
- faithful: everything agrees with the material; needs_fix: one or more local discrepancies; unfaithful: a claim contradicts the material.
- At most {MAX_WORDS} words. Write mathematics in plain words or in $…$ LaTeX; no [[lean:…]] tags.
- Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company."""


def instructions_v3(n: int) -> str:
    return f"""{MARKER} {SUMMARY_AUDIT_V3} · summary audit

You are the referee of the opening summary of a book that explains a formally verified Lean 4 proof. You get the MATERIAL each step was written from (each chapter's headline, goal and main statements, the chapters it builds on and the milestones it carries), the MAIN LINE, THE AUTHOR'S REMARK (a paraphrase of the author's note, with its 20 milestones checked against the Lean and the anchor statements), and the SUMMARY. Check the summary against the material, item by item:
- every step: each claim about its chapter (what is assumed, what is concluded, every exception or side condition); its Intuition line (does it say what the material supports about the step's role?); its Key formula (does the display say exactly what the tagged declaration states, with no added or dropped hypothesis, and is the tag one of the chapter's names?); any milestone it names (is the milestone listed for that chapter, and is it worded by its status: exact "states", named "the archive's version of", related "related to"?); and whether the chapters on its "Uses" line are ones the material says it builds on;
- the overview ("How the proof works"): each claim about how the proof runs, against the main line and the chapters; the remark's idea must be attributed to the note, never presented as a statement of the Lean;
- the horizon ("What the archive formalizes along the way"): only results the material states, only milestones whose status is exact or named, and no claim of novelty or reception;
- the outlook: each claim against the final theorems and the chapters;
- whether an implication is presented as an equivalence, a hypothesis is dropped or added, or a result is credited to the wrong chapter.

Do not rewrite the summary. Think briefly: the findings belong in the notes. Output exactly this, with nothing before or after:
VERDICT: faithful | needs_fix | unfaithful

## Notes
- Overview faithful: <one line saying what you checked>
- Step 1 faithful: <one line>
- Step 6 needs_fix: <exactly what differs from the material, and what the material says instead>
- Horizon faithful: <one line>
- Outlook faithful: <one line>

Rules:
- One bullet for the overview, one for each of the {n} steps, one for the horizon and one for the outlook. The verdict must agree with the bullets.
- faithful: everything agrees with the material; needs_fix: one or more local discrepancies; unfaithful: a claim contradicts the material.
- At most {MAX_WORDS + 200} words. Write mathematics in plain words or in $…$ LaTeX; no [[lean:…]] tags.
- Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company."""


SUMMARY_AUDIT_V4 = "sa3"  # book v4: also each step's four beats and its "Hands to" line, and the overview's route
_V3_STEP = "and whether the chapters on its \"Uses\" line are ones the material says it builds on;"
_V4_STEP = ("its four beats (Setup, Key trick, Why it closes, Hands on): does each say only what the chapter's material and "
            "its FOUR BEATS support, is the key trick the chapter's own idea and not an argument the summary supplies, does "
            "\"Why it closes\" follow from results the material states with no link left to the reader, and is the key "
            "formula the statement the beats are about; whether the chapters on its \"Uses\" line are ones the material "
            "says it builds on, and the chapters on its \"Hands to\" line ones its HANDS TO list names;")
_V3_OVERVIEW = "each claim about how the proof runs, against the main line and the chapters;"
_V4_OVERVIEW = ("each claim about how the proof runs, against the main line and the chapters, and the route it states in the "
                "order of the argument: every link must be one the main line states, credited to the right chapter;")


def instructions_v4(n: int) -> str:
    base = instructions_v3(n)
    assert _V3_STEP in base and _V3_OVERVIEW in base
    return base.replace(f"{MARKER} {SUMMARY_AUDIT_V3} · summary audit", f"{MARKER} {SUMMARY_AUDIT_V4} · summary audit") \
        .replace(_V3_STEP, _V4_STEP).replace(_V3_OVERVIEW, _V4_OVERVIEW) \
        .replace("the MAIN LINE, THE AUTHOR'S REMARK", "its four beats when it has them, the chapters that build on it, "
                 "the MAIN LINE, THE AUTHOR'S REMARK") \
        .replace(f"At most {MAX_WORDS + 200} words.", f"At most {MAX_WORDS + 300} words.")


def prompt_version(*, v3: bool = False, v4: bool = False) -> str:
    return SUMMARY_AUDIT_V4 if v4 else SUMMARY_AUDIT_V3 if v3 else SUMMARY_AUDIT_VERSION


def fingerprint(n: int, *, v3: bool = False, v4: bool = False) -> str:
    if v4:
        return hashlib.sha256(f"{SUMMARY_AUDIT_V4}\0{instructions_v4(n)}".encode()).hexdigest()[:10]
    if v3:
        return hashlib.sha256(f"{SUMMARY_AUDIT_V3}\0{instructions_v3(n)}".encode()).hexdigest()[:10]
    return hashlib.sha256(f"{SUMMARY_AUDIT_VERSION}\0{instructions(n)}".encode()).hexdigest()[:10]


def audit_input(material: str, summary_md: str, *, version: int) -> str:
    return (f"{material}\n\nSUMMARY TO AUDIT (version {version})\n\n{summary_md}\n\nWrite the audit now.")


@dataclass
class SummaryAuditDoc:
    verdict: str | None
    notes_md: str
    items: list[dict[str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def findings(self) -> list[dict[str, str]]:
        return [i for i in self.items if i["verdict"] != "faithful"]


def _ref(raw: str) -> str:
    r = raw.strip().lower()
    m = re.match(r"step\s+(\d+)", r)
    if m:
        return f"step:{int(m.group(1))}"
    if "arc" in r or "overview" in r or "how the proof works" in r:
        return "arc"  # the overview takes the arc's place in a book-v3 summary
    if "horizon" in r or "formalizes" in r:
        return "horizon"
    return "outlook"


def parse(text: str) -> SummaryAuditDoc:
    raw = strip_reasoning(text or "").strip()
    m = VERDICT.search(raw)
    verdict = _verdict(m.group(1)) if m else None
    body = raw[m.end():] if m else raw
    body = re.sub(r"^[ \t]*##[ \t]+Notes[ \t]*$", "", body, count=1, flags=re.I | re.M).strip()
    items = [{"ref": _ref(it.group("ref")), "verdict": _verdict(it.group("verdict")), "note": it.group("note").strip()}
             for it in ITEM.finditer(body)]
    doc = SummaryAuditDoc(verdict=verdict, notes_md=body, items=items)
    if verdict is None:
        doc.problems.append("no VERDICT: line")
    return doc


def check(doc: SummaryAuditDoc, n: int, *, v3: bool = False) -> SummaryAuditDoc:
    words = len(prose_text(doc.notes_md).split())
    if words > HARD_WORDS:
        doc.problems.append(f"{words} words: a summary audit has at most {HARD_WORDS}")
    steps = {i["ref"] for i in doc.items if i["ref"].startswith("step:")}
    missing = [k for k in range(1, n + 1) if f"step:{k}" not in steps]
    if missing:
        doc.problems.append(f"no bullet for step(s) {', '.join(str(k) for k in missing[:8])}")
    if doc.verdict == "faithful" and doc.findings:
        doc.problems.append("the verdict says faithful, but a bullet says something needs a fix")
    if doc.verdict in ("needs_fix", "unfaithful") and not doc.findings:
        doc.problems.append(f"the verdict says {doc.verdict}, but no bullet says what")
    if TAG.search(doc.notes_md):
        doc.warnings.append("the notes carry [[lean:…]] tags; they are shown as written")
    prose = prose_text(doc.notes_md)
    for pattern, what in TELEMETRY:
        hit = pattern.search(prose)
        if hit:
            doc.problems.append(f"graph statistics in the notes ({what}: {hit.group(0)!r})")
    hit = BANNED.search(doc.notes_md)
    if hit:
        doc.problems.append(f"the word {hit.group(0)!r} may not appear")
    if v3:
        refs = {i["ref"] for i in doc.items}
        for ref, name in (("arc", "the overview"), ("horizon", "the horizon")):
            if ref not in refs:
                doc.warnings.append(f"no bullet for {name}")
    doc.problems = list(dict.fromkeys(doc.problems))
    return doc


def fix_problems(items: list[dict[str, Any]]) -> list[str]:
    """R3's findings on a summary, as the problems its fix round is told."""
    out = []
    for i in items:
        if i["verdict"] == "faithful":
            continue
        ref = i["ref"]
        where = (f"step {ref[5:]}" if ref.startswith("step:") else "the arc or overview" if ref == "arc"
                 else "the horizon section" if ref == "horizon" else "the closing section")
        out.append(f"R3 audit ({i['verdict']}): {where}: {i['note']}")
    return out


def by_step(items: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """ref -> {verdict, note}, for the API (step:k, arc, outlook)."""
    return {i["ref"]: {"verdict": i["verdict"], "note": i["note"]} for i in items}
