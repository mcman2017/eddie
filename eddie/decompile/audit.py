"""R3's rigor audit of one proof chapter version: every tagged statement and every proof step, read
against the Lean the author had. The audit rewrites nothing; its notes are shown beside the human
proof, and a version it does not find faithful gets one fix round (eddie/decompile/run.py).

The reply is plain Markdown (never JSON): a `VERDICT:` line, then one bullet per item checked.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from eddie.decompile.bundle import Bundle
from eddie.decompile.checks import BANNED, TELEMETRY
from eddie.decompile.latex import prose_text
from eddie.decompile.parse import strip_reasoning
from eddie.decompile.prompts import chapter_line
from eddie.decompile.tags import TAG

MARKER = "EDDIE-DECOMPILE-AUDIT"
AUDIT_VERSION = "ra1"
MAX_WORDS = 400
VERDICT = re.compile(r"^[ \t]*\**[ \t]*VERDICT[ \t]*:?\**[ \t]*\**[ \t]*(faithful|needs[ _-]?fix|unfaithful)\b", re.I | re.M)
# "- [[lean:X]] faithful: …", "- Step 3 needs_fix: …", and the labels Ember also writes ("- Step Theorem 11 proof needs_fix: …")
ITEM = re.compile(r"^[ \t]*[-*][ \t]+(?P<ref>\[\[lean:[^\]\s]+\]\]|Step\b[^\n:]*?)[ \t,:—–-]*"
                  r"\**(?P<verdict>faithful|needs[ _-]?fix|unfaithful)\**[ \t]*[:—–-]?[ \t]*(?P<note>.*)$", re.I | re.M)
HARD_WORDS = 1_000  # the prompt asks for about MAX_WORDS; a thorough audit of a long chapter may run longer

INSTRUCTIONS = f"""{MARKER} {AUDIT_VERSION} · audit

You are the referee of one chapter of a book that explains a formally verified Lean 4 proof. You get the MATHEMATICAL SOURCE (the Lean the author had) and the CHAPTER. Check the chapter against the Lean, item by item:
- every statement tagged [[lean:Name]]: what is quantified and in which order, every hypothesis (none missing, none added: for example never "primitive" unless the Lean says IsPrimitive), every exception or side condition (such as χ ≠ 1 or s ≠ 1, or the trivial zeros −2(n+1) for n ∈ ℕ), and the conclusion;
- every numbered proof step: whether the Lean proof takes that step, and whether each lemma is applied to the arguments the Lean applies it to;
- whether an implication is presented as an equivalence, or a result imported from another chapter is presented as proved here.

Do not rewrite the chapter. Think briefly: the findings belong in the notes. Output exactly this, with nothing before or after:
VERDICT: faithful | needs_fix | unfaithful

## Notes
- [[lean:FullName]] faithful: <one line saying what you checked>
- [[lean:FullName]] needs_fix: <exactly what differs from the Lean, and what the Lean says instead>
- Step 3 needs_fix: <what the step claims that the Lean proof does not do>

Rules:
- faithful: every tagged statement and every step agrees with the Lean; needs_fix: one or more local discrepancies; unfaithful: a statement or a step contradicts the Lean.
- One bullet for each declaration the chapter states with a tag, and one for each proof step you flag. The verdict must agree with the bullets.
- At most {MAX_WORDS} words. Write mathematics in plain words or in $…$ LaTeX; tag only names that appear in the source.
- Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company."""


AUDIT_V3 = "ra2"  # book v3: the same audit, plus the chapter's claims about the author's remark
REMARK_RULE = """- the source's THE AUTHOR'S REMARK section, when there is one: every milestone of the note the chapter names must be listed there, worded by its status (exact: "states"; named: "is the archive's version of"; related: "is related to"), and every caution heeded; nothing from the note may be presented as a statement of the Lean. Flag a slip as a step bullet, for example "- Step Goal needs_fix: …";"""
INSTRUCTIONS_V3 = INSTRUCTIONS.replace(f"{MARKER} {AUDIT_VERSION} · audit", f"{MARKER} {AUDIT_V3} · audit").replace(
    "- whether an implication is presented as an equivalence,", REMARK_RULE + "\n- whether an implication is presented as an equivalence,")


AUDIT_V4 = "ra3"  # book v4: the book-v3 audit, plus the four beats of the Goal section and the joints
BEATS_RULE = """- the four beats in the Goal section (Setup, Key trick, Why it closes, Hands on): each must be something the source shows. The key trick must be a step the Lean takes, carried by the declaration it tags; "why it closes" must follow from results the chapter states, with no link left to the reader; "hands on" must name chapters the CHAPTER CONTEXT lists as building on this one. The four classical proofs after the chapter show how tight a beat should be (they are a bar for rigour only, never content to check against). Flag a beat that claims more than the source shows, or that leaves its conclusion unsupported, as a step bullet, for example "- Step Key trick needs_fix: …";
- every sentence that explains a declaration marked "a joint of the argument" in the source: it must say what that declaration's Lean statement says, and no more;"""
INSTRUCTIONS_V4 = INSTRUCTIONS_V3.replace(f"{MARKER} {AUDIT_V3} · audit", f"{MARKER} {AUDIT_V4} · audit").replace(
    "- whether an implication is presented as an equivalence,", BEATS_RULE + "\n- whether an implication is presented as an equivalence,")
assert BEATS_RULE in INSTRUCTIONS_V4 and INSTRUCTIONS_V4.startswith(f"{MARKER} {AUDIT_V4}")


def instructions(*, remark: bool = False, beats: bool = False) -> str:
    return INSTRUCTIONS_V4 if beats else INSTRUCTIONS_V3 if remark else INSTRUCTIONS


def prompt_version(*, remark: bool = False, beats: bool = False) -> str:
    return AUDIT_V4 if beats else AUDIT_V3 if remark else AUDIT_VERSION


def fingerprint(*, remark: bool = False, beats: bool = False) -> str:
    if beats:
        return hashlib.sha256(f"{AUDIT_V4}\0{INSTRUCTIONS_V4}".encode()).hexdigest()[:10]
    if remark:
        return hashlib.sha256(f"{AUDIT_V3}\0{INSTRUCTIONS_V3}".encode()).hexdigest()[:10]
    return hashlib.sha256(f"{AUDIT_VERSION}\0{INSTRUCTIONS}".encode()).hexdigest()[:10]


def audit_input(bundle: Bundle, *, version: int, headline: str | None, proof_md: str, bar: str | None = None) -> str:
    """`bar` (book v4): the four classical proofs, after the chapter, as the bar for how tight a beat should be."""
    tail = f"\n\n{bar}" if bar else ""
    return (f"{chapter_line(bundle)}\n\n{bundle.render()}\n\nCHAPTER TO AUDIT (version {version})\n"
            f"HEADLINE: {headline or '(none)'}\n\n{proof_md}{tail}\n\nWrite the audit now.")


@dataclass
class AuditDoc:
    verdict: str | None
    notes_md: str
    items: list[dict[str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def findings(self) -> list[dict[str, str]]:
        return [i for i in self.items if i["verdict"] != "faithful"]


def _verdict(raw: str) -> str:
    v = raw.lower().replace(" ", "_").replace("-", "_")
    return "needs_fix" if v.startswith("needs") else v


def parse_audit(text: str) -> AuditDoc:
    raw = strip_reasoning(text or "").strip()
    m = VERDICT.search(raw)
    verdict = _verdict(m.group(1)) if m else None
    body = raw[m.end():] if m else raw
    body = re.sub(r"^[ \t]*##[ \t]+Notes[ \t]*$", "", body, count=1, flags=re.I | re.M).strip()
    items = []
    for it in ITEM.finditer(body):
        ref = it.group("ref")
        tag = TAG.search(ref)
        step = re.sub(r"^Step\b[ \t]*", "", ref, flags=re.I).strip()
        items.append({"ref": f"lean:{tag.group(1)}" if tag else f"step:{step or '?'}",
                      "verdict": _verdict(it.group("verdict")), "note": it.group("note").strip()})
    doc = AuditDoc(verdict=verdict, notes_md=body, items=items)
    if verdict is None:
        doc.problems.append("no VERDICT: line")
    return doc


def check_audit(doc: AuditDoc, bundle: Bundle) -> AuditDoc:
    words = len(prose_text(doc.notes_md).split())
    if words > HARD_WORDS:
        doc.problems.append(f"{words} words: an audit has at most {HARD_WORDS}")
    if not doc.items:
        doc.problems.append("no '- [[lean:Name]] faithful|needs_fix: …' bullets")
    names = bundle.names
    for t in sorted(set(TAG.findall(doc.notes_md))):
        if t not in names:
            doc.problems.append(f"[[lean:{t}]] is not a declaration in this chapter's source")
    if doc.verdict == "faithful" and doc.findings:
        doc.problems.append("the verdict says faithful, but a bullet says something needs a fix")
    if doc.verdict in ("needs_fix", "unfaithful") and not doc.findings:
        doc.problems.append(f"the verdict says {doc.verdict}, but no bullet says what")
    prose = prose_text(doc.notes_md)
    for pattern, what in TELEMETRY:
        hit = pattern.search(prose)
        if hit:
            doc.problems.append(f"graph statistics in the notes ({what}: {hit.group(0)!r})")
    hit = BANNED.search(doc.notes_md)
    if hit:
        doc.problems.append(f"the word {hit.group(0)!r} may not appear")
    doc.problems = list(dict.fromkeys(doc.problems))
    return doc


def fix_problems(items: list[dict[str, Any]]) -> list[str]:
    """R3's findings as PROBLEMS for the chapter's fix round (the existing refine pass)."""
    out = []
    for i in items:
        if i["verdict"] == "faithful":
            continue
        ref = i["ref"]
        where = f"[[lean:{ref[5:]}]]" if ref.startswith("lean:") else f"proof step {ref[5:]}"
        out.append(f"R3 audit ({i['verdict']}): {where}: {i['note']}")
    return out


# what a stored audit reply failed that a later parser cannot revisit
REPLY_PROBLEMS = re.compile(r"^(?:the reply was cut off|the prompt \(|no VERDICT)")


def untag_outside(text: str, bundle: Bundle, exists: Any) -> tuple[str, list[str]]:
    """Tags naming real archive declarations that this chapter's source does not quote become plain `code` names,
    as in a chapter (the reader could not open them); a tag naming nothing in the archive stays, for the check."""
    from eddie.decompile.tags import untag_unquoted

    out, n = untag_unquoted(text, bundle.names, exists)
    return out, ([f"{n} tags named declarations outside this chapter's source; they are plain names now"] if n else [])


def reread(row: dict[str, Any], bundle: Bundle, exists: Any = None) -> AuditDoc | None:
    """A stored failed audit, read again with today's parser and checks: its notes are unchanged (the model's
    words), only what Eddie derived from them is recomputed (a tag outside the source becomes a plain name, when
    `exists` says it names a real declaration). None unless it passes now and failed only on rules."""
    import json

    problems = json.loads(row["problems"]) if isinstance(row["problems"], str) else row["problems"]
    if row.get("verdict") is None or any(REPLY_PROBLEMS.match(p) for p in problems):
        return None
    notes, warnings = untag_outside(row["notes_md"], bundle, exists) if exists else (row["notes_md"], [])
    doc = parse_audit(f"VERDICT: {row['verdict']}\n\n{notes}")
    doc.warnings += warnings
    check_audit(doc, bundle)
    return None if doc.problems else doc
