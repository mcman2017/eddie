"""A worked example for a chapter whose Lean speaks about zeta(s), L(s, chi) or the critical strip.

The example takes the chapter's main statements and works them out at concrete values, step by step,
labelled as an illustration (it proves nothing new). Every decimal it writes must come from the table
Eddie computes with mpmath (`facts.py`), so a misremembered value is caught before it can be shown.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from eddie.decompile.bundle import REMARK_ROLE, Bundle
from eddie.decompile.checks import BANNED, TELEMETRY, TRIVIAL_WRONG, KatexChecker, _statement
from eddie.decompile.facts import Facts, matches
from eddie.decompile.latex import blocks, excerpt, math_segments, prose_text, split_math
from eddie.decompile.parse import strip_reasoning
from eddie.decompile.prompts import FORMATTING, chapter_line
from eddie.decompile.tags import TAG

MARKER = "EDDIE-DECOMPILE-EXAMPLE"
EXAMPLE_VERSION = "ex1"
SECTIONS = ("Setting", "Worked steps", "What it shows")
MIN_WORDS, MAX_WORDS = 150, 650
SMALL = 20  # integers up to this size are arithmetic, not facts
# the Lean words that make a chapter about zeta, L-functions, characters or the critical strip
ANALYTIC = re.compile(r"riemannZeta|LFunction|LSeries|DirichletCharacter|completedRiemannZeta|RiemannHypothesis")

INSTRUCTIONS = f"""{MARKER} {EXAMPLE_VERSION} · example

You write the worked example for one chapter of a book that explains a formally verified Lean 4 proof. A worked example takes one of the chapter's main statements and works it out at concrete values a reader can check, step by step, so the abstract statement becomes tangible. It illustrates the statement; it proves nothing new.

Rules (these override everything else):
1. Numbers. Use only numbers from the NUMERIC FACTS block (you may round them or cut them to fewer decimals) and small integers you compute in a displayed step. Never write any other decimal. When a value comes from the table, say so ("Eddie's table gives $\\gamma_1 = 14.134725$").
2. Faithful statements. State the result you illustrate exactly as the chapter does, with its tag [[lean:FullName]], and keep every hypothesis and exception. The trivial zeros are $s = -2(n+1)$ for $n \\in \\mathbb{{N}}$, that is $-2, -4, -6, \\dots$, never $-2n$.
3. Steps. Each numbered step says what is computed and why it agrees with the statement, for example that a zero of the table lies on the line $\\operatorname{{Re}}(s) = \\tfrac{{1}}{{2}}$, or that a trivial zero is excluded by the hypothesis.
4. Tags only for names in the chapter's source. Never mention counts of declarations or modules, percentages or other graph statistics, the software, any model or company.
5. Length: 200 to 500 words.

{FORMATTING}

Output format (exactly this, with nothing before or after):
EXAMPLE: <a title of at most 12 words>

## {SECTIONS[0]}
<which statement of the chapter, with its tag, and the concrete values chosen>

## {SECTIONS[1]}
1. <a step, with its computation>
2. <the next step>

## {SECTIONS[2]}
<one short paragraph: what the computation illustrates, and that it is an illustration, not part of the formal proof>"""


def instructions() -> str:
    return INSTRUCTIONS


def fingerprint() -> str:
    return hashlib.sha256(f"{EXAMPLE_VERSION}\0{INSTRUCTIONS}".encode()).hexdigest()[:10]


def applies(bundle: Bundle) -> bool:
    """Whether the chapter's own Lean is about zeta, L-functions, characters or the critical strip, or the remark
    crosswalk opts the chapter in (book v3: chapter 10 states the Chowla–Selberg formula). The remark's anchors added
    to a bundle never count on their own."""
    if (bundle.remark or {}).get("example"):
        return True
    return any(ANALYTIC.search(d.text) for d in bundle.own if not d.role.startswith(REMARK_ROLE))


def cited_statements(bundle: Bundle, proof_md: str) -> str:
    by_name = bundle.by_name()
    out = []
    for name in dict.fromkeys(TAG.findall(proof_md)):
        d = by_name.get(name)
        if d is not None:
            out.append(f"[{d.label}] {d.kind} {name}\n```lean\n{_statement(d.kind, d.text).strip()}\n```")
    return "\n".join(out[:16])


def example_input(bundle: Bundle, *, version: int, headline: str | None, proof_md: str, facts: Facts) -> str:
    return (f"{chapter_line(bundle)}\n\nTHE CHAPTER (version {version})\nHEADLINE: {headline or '(none)'}\n\n{proof_md}\n\n"
            f"LEAN STATEMENTS THE CHAPTER CITES (statements, not proofs)\n{cited_statements(bundle, proof_md)}\n\n"
            f"{facts.render()}\n\nYou may cite exactly these names with [[lean:…]]: {', '.join(sorted(bundle.names))}.\n\n"
            "Write the worked example now.")


@dataclass
class ExampleDoc:
    title: str | None
    sections: list[tuple[str, str]]
    review: str | None = None
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def markdown(self) -> str:
        return "\n\n".join(f"## {t}\n\n{b.strip()}" for t, b in self.sections).strip()


_TITLE = re.compile(r"^[ \t]*\**[ \t]*EXAMPLE[ \t]*:\**[ \t]*(.+?)[ \t]*$", re.I | re.M)
_H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)


def _section(title: str) -> str | None:
    t = " ".join(re.sub(r"[^a-z ]", " ", title.lower()).split())
    if t.startswith("setting"):
        return SECTIONS[0]
    if "worked" in t or t.startswith("steps"):
        return SECTIONS[1]
    if "shows" in t:
        return SECTIONS[2]
    return None


def parse_example(text: str) -> ExampleDoc:
    raw = strip_reasoning(text or "").strip()
    review = None
    rv = re.search(r"^##[ \t]+Review\b.*$", raw, re.I | re.M)
    if rv:
        nxt = _TITLE.search(raw, rv.end())
        end = nxt.start() if nxt else len(raw)
        review = raw[rv.end():end].strip()
        raw = (raw[:rv.start()] + raw[end:]).strip()
    m = _TITLE.search(raw)
    doc = ExampleDoc(title=m.group(1).strip().strip("*").strip() if m else None, sections=[], review=review)
    if m is None:
        doc.problems.append("no EXAMPLE: line")
    found: dict[str, str] = {}
    heads = list(_H2.finditer(raw))
    for i, h in enumerate(heads):
        canon = _section(h.group(1))
        body = raw[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(raw)].strip()
        if canon is None:
            doc.warnings.append(f"extra heading {h.group(1)!r} dropped")
            continue
        found[canon] = (found.get(canon, "") + "\n\n" + body).strip()
    for s in SECTIONS:
        if not found.get(s):
            doc.problems.append(f"missing section {s!r}")
        else:
            doc.sections.append((s, found[s]))
    return doc


NUMBER = re.compile(r"(?<![\w.])[-−]?\d+(?:\.\d+)?(?![\w])")


def _numbers(md: str) -> list[str]:
    """Every number in the prose and the math, outside tags and code."""
    text = TAG.sub(" ", md)
    out = []
    for block in blocks(text):
        for seg in split_math(block):
            if seg.kind != "code":
                out += NUMBER.findall(seg.text.replace("{", " ").replace("}", " "))
    return out


def check_example(doc: ExampleDoc, bundle: Bundle, facts: Facts, *, katex: KatexChecker | None,
                  require_katex: bool = True) -> ExampleDoc:
    md = doc.markdown
    words = len(md.split())
    doc.stats["words"] = words
    if not MIN_WORDS <= words <= MAX_WORDS:
        doc.problems.append(f"{words} words: a worked example needs {MIN_WORDS} to {MAX_WORDS}")
    steps = dict(doc.sections).get(SECTIONS[1], "")
    if len(re.findall(r"^\s*\d+\.\s", steps, re.M)) < 2:
        doc.problems.append("the worked steps need at least two numbered steps")
    formulas, math_problems = math_segments(md)
    doc.problems += math_problems
    doc.stats["formulas"] = len(formulas)
    if not formulas:
        doc.problems.append("no formulas: a worked example computes in symbols")
    if katex is not None:
        for i, msg in katex.check([(f.text, f.kind == "display") for f in formulas]):
            doc.problems.append(f"KaTeX cannot render {excerpt(formulas[i].text)!r}: {msg}")
    elif require_katex:
        doc.problems.append("the KaTeX check did not run (install web dependencies: npm --prefix web install)")
    tags = TAG.findall(md)
    doc.stats["tags"] = len(tags)
    if not tags:
        doc.problems.append("no [[lean:…]] tag: name the statement the example illustrates")
    for t in sorted(set(tags)):
        if t not in bundle.names:
            doc.problems.append(f"[[lean:{t}]] is not a declaration in this chapter's source")
    table = facts.decimals()
    known_ints = facts.integers()
    for raw in dict.fromkeys(_numbers(md)):
        try:
            value = Decimal(raw.replace("−", "-"))
        except InvalidOperation:
            continue
        exp = value.as_tuple().exponent
        places = -exp if isinstance(exp, int) and exp < 0 else 0
        if places >= 2 and not (matches(value, table) or matches(-value, table)):
            doc.problems.append(f"the number {raw} is not in Eddie's computed table (use the table's values)")
        elif places == 0 and abs(int(value)) > SMALL and int(value) not in known_ints and -int(value) not in known_ints:
            doc.problems.append(f"the number {raw} is not in Eddie's computed table")
    for block in blocks(md):
        if TRIVIAL_WRONG.search(prose_text(block)) or any(TRIVIAL_WRONG.search(s.text) for s in split_math(block)
                                                          if s.kind in ("inline", "display")):
            doc.problems.append(f"{excerpt(block, 60)!r} writes the trivial zeros as -2n; they are -2(n+1) for n in N")
            break
    prose = prose_text(md)
    for pattern, what in TELEMETRY:
        hit = pattern.search(prose)
        if hit:
            doc.problems.append(f"graph statistics in the example ({what}: {hit.group(0)!r})")
    for text in (md, doc.title or ""):
        hit = BANNED.search(text)
        if hit:
            doc.problems.append(f"the word {hit.group(0)!r} may not appear")
            break
    doc.problems = list(dict.fromkeys(doc.problems))
    return doc
