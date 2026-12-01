"""Instructions and inputs for the decompiler's draft pass and its refine passes.

The model answers in plain Markdown (never JSON: a JSON string would mangle LaTeX backslashes),
in a fixed shape that `parse.parse_reply` reads back: a `HEADLINE:` line, then the four sections.
The ground rules come first and are repeated in every refine pass, because the refine pass is
where a model is most tempted to "improve" a statement beyond what the Lean says.
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from eddie.decompile.bundle import MAINLINE_SLUG, Bundle
from eddie.decompile.parse import SECTIONS

DECOMPILE_VERSION = "dc1"
MARKER = "EDDIE-DECOMPILE"  # first line of every decompiler instruction (the rehearsal mock keys on it)
REVIEW_WORDS = 250

GROUND_RULES = """\
Ground rules (these override everything else):
1. Faithful statements. Every definition, hypothesis, equation and theorem must say exactly what the cited Lean declaration states: keep every hypothesis, every quantifier in its order, and every exception (for example "χ ≠ 1 or s ≠ 1", or "s is not a trivial zero −2(n+1)"). Never strengthen, weaken or generalize a statement, and never add one the source does not contain. The slips to avoid most: adding a hypothesis the Lean lacks (such as "primitive"); writing the trivial zeros as −2n instead of −2(n+1) with n ∈ ℕ; calling an implication an equivalence ("if and only if") when the Lean proves one direction.
1b. Full statements. Every Theorem, Lemma or Definition block states its content in words and symbols, never just its name. A theorem whose Lean statement takes a named hypothesis, such as (h : UpperTheory.EveryCharacter), states it: "Assume EveryCharacter [[lean:UpperTheory.EveryCharacter]]. Then …". Write Mathlib's Gammaℝ as $\\Gamma_{\\mathbb{R}}$, never as a plain $\\Gamma$.
2. No invented steps. Each proof step must be one the Lean proof takes. When the source does not show how something is proved (a result imported from another chapter, a Mathlib lemma, or a body cut with "-- … (proof cut here …)"), say where the proof lives ("proved in Chapter 2", "a standard Mathlib result", "the remaining formal steps are in the source") instead of supplying an argument of your own.
3. Tags. Put [[lean:FullName]] right after the bold label of every Theorem, Lemma, Proposition, Corollary or Definition, writing the declaration's full name exactly as the source spells it after its [L…] or [M…] label (for example [[lean:Formalism.VW.critLine]], never [[lean:L3]]): **Theorem 1 (Riemann hypothesis).** [[lean:riemannHypothesis]] For every … You may also tag a sentence that uses a result. Never tag a name that is not in the source.
4. Other chapters. A result imported from another chapter is cited by chapter number ("by the main theorem of Chapter 2 [[lean:Name]]"); do not re-prove it.
5. Mathlib. An [M…] entry is a standard library declaration: state it as its Lean statement says (the statement, not the docstring, is authoritative) and say it comes from Mathlib.
6. Notation. Translate Lean into standard mathematics: `s.re` is $\\operatorname{Re}(s)$; `riemannZeta s` is $\\zeta(s)$; `DirichletCharacter.LFunction χ s` (or `LFunction χ s`) is $L(s,\\chi)$; `χ : DirichletCharacter ℂ N` is "a Dirichlet character $\\chi$ modulo $N$"; `[NeZero N]` is $N \\ge 1$; `χ ≠ 1` is "$\\chi$ is not the trivial character"; `χ⁻¹` is the inverse character $\\chi^{-1}$; `1 / 2` is $\\tfrac{1}{2}$; ∀, ∃, →, ∧, ∨, ¬ become quantifiers and connectives, in words or symbols. Keep Lean names in tags, not in sentences.
7. No statistics. The CHAPTER CONTEXT is for orientation only. Never mention counts of declarations or modules, percentages, dominator sizes, "gates", reference counts or any other graph statistic.
8. No machinery. Do not mention the software, the pipeline, any model or company, or any 3D view. Never write the words "meta", "anthropic" or "claude"."""

FORMATTING = """\
Math formatting:
- Inline math in single dollars, e.g. $\\zeta(s) = 0$. Display math in double dollars on lines of their own:
$$
L(s,\\chi) \\neq 0 \\quad \\text{whenever} \\quad \\operatorname{Re}(s) > \\tfrac{1}{2}.
$$
- Use only LaTeX that KaTeX renders: \\frac, \\tfrac, \\operatorname, \\mathbb, \\mathrm, \\text, \\sum, \\prod, \\lim, \\le, \\ge, \\ne, \\neq, \\in, \\notin, \\subseteq, \\forall, \\exists, \\implies, \\iff, \\land, \\lor, \\neg, \\mid, \\gcd, \\pmod, \\chi, \\zeta, \\Gamma, \\Lambda, \\overline, \\cdot, and the aligned and cases environments. No \\newcommand, \\def, \\label, \\ref, \\tag, \\href, colours or HTML.
- Never use $ for money, never leave a $ unclosed, and never put math inside `backticks`.
- Paragraphs and short lists; "1." numbered lists for proof steps; **bold** only for labels such as **Theorem 2.** or **Proof.**; no italics, links, tables or HTML. End each proof with ∎."""

OUTPUT_FORMAT = f"""\
Output format (exactly this, with nothing before or after):
HEADLINE: <one sentence of at most 16 words saying what the chapter proves>

## {SECTIONS[0]}
<what this chapter establishes, in plain words and in symbols, and why the main theorem needs it>

## {SECTIONS[1]}
<the objects of the chapter with their domains and notation; each definition with its tag>

## {SECTIONS[2]}
<the key lemmas and reductions as explicit statements with tags, and how their hypotheses connect>

## {SECTIONS[3]}
<the chapter's main theorem(s) with tags, then a numbered, step-by-step proof that follows the Lean proof and cites earlier results>"""


BANK_PATH = Path(__file__).with_name("few_shot_human_proofs.md")


@lru_cache(maxsize=1)
def few_shot_bank() -> str:
    return BANK_PATH.read_text(encoding="utf-8").strip()


def draft_instructions() -> str:
    return f"""{MARKER} {DECOMPILE_VERSION} · draft

You are a research mathematician writing one chapter of a book that explains a formally verified proof to mathematically literate readers. Your only source of truth is the Lean 4 code in the MATHEMATICAL SOURCE section of the user message. Write the chapter the way a careful human mathematician writes a textbook proof: clear prose, real notation and equations, explicit hypotheses, and step-by-step reasoning that follows the formal proof.

{GROUND_RULES}

{FORMATTING}

{OUTPUT_FORMAT}

Length: 800 to 1,600 words in all. When the formal proof is a chain of one-line applications, narrate the chain: state each statement in symbols, then say which result is applied to which, as the last paragraph of Example 5 does.

STYLE EXAMPLES (style only: never reuse their content, numbers or tags)

{few_shot_bank()}"""


def refine_instructions() -> str:
    return f"""{MARKER} {DECOMPILE_VERSION} · refine

You are the second reader of a chapter that explains a formally verified Lean 4 proof. You get the same MATHEMATICAL SOURCE the author had, the CURRENT CHAPTER, and the AUTOMATIC CHECKS it failed or was warned about.

Before writing, check every tagged statement against its Lean text, item by item:
- the binders: what is quantified, over which domain, in which order;
- each hypothesis (every argument before the final colon, every antecedent of →), and that no hypothesis was added: for example never "primitive" unless the Lean says IsPrimitive;
- every exception or side condition (such as χ ≠ 1 ∨ s ≠ 1, s ≠ 0 ∨ N ≠ 1, or the trivial zeros −2(n+1));
- the conclusion;
- when a lemma is applied to a specific argument (say χ⁻¹ or 1 − s), the instantiated formula, symbol by symbol;
- every displayed equation, against the Lean statement it comes from (the same function on both sides of an equation is almost always a slip).

Think briefly: your findings belong in the review, not in long private reasoning (the answer has a hard length limit).

Do two things, in this order:
1. Write "## Review" and then a short bulleted list, at most {REVIEW_WORDS} words in all, of the problems you found: statements that differ from the cited Lean (a missing or extra hypothesis, a quantifier in the wrong order, a missing exception), proof steps the Lean source does not take, undefined or inconsistent notation, broken LaTeX, and every finding of the automatic checks. Keep it short: the chapter matters more.
2. Then output the complete corrected chapter, starting with its HEADLINE: line, in exactly the format below. Fix every problem you listed; keep what is right; keep the chapter between 800 and 1,600 words.

{GROUND_RULES}

{FORMATTING}

{OUTPUT_FORMAT}"""


def chapter_line(bundle: Bundle) -> str:
    if bundle.slug == MAINLINE_SLUG:
        on = ", ".join(str(n["chapter"]) for n in bundle.builds_on)
        return f"MAIN LINE: the chain of results that carries the proof, across Chapters {on} of {bundle.chapters}"
    return f"CHAPTER: Chapter {bundle.chapter} of {bundle.chapters}, {bundle.title}"


# What the main line's own input adds (it is written with the chapter instructions, as chapter 0).
MAINLINE_TASK = """\
THE TASK: this is the book's main line, not one chapter. Write it in the same four sections:
- Goal: what the line establishes, from its inputs to the Riemann hypothesis, and the chapter that proves each link.
- Definitions: the objects the line needs: the smoothed von Mangoldt sum, the windows, the ranks with the chain length, EveryCharacter.
- Key lemmas: the ceiling and the theorem that proves it, Landau's step from a ceiling on windows to the absence of zeros, the positivity of each step of the chain of theta lifts, and the junction where the two branches meet.
- Main theorem: the Riemann hypothesis, with a numbered proof that follows the line link by link, citing the chapter of every result it uses.
Every result here is proved in its own chapter: state it exactly as its Lean statement says, cite its chapter, and never prove it again."""

# How a chapter of book v2 is told about the main line (its input, never its instructions: the prompt
# fingerprint stays the one of the chapters it revises, and the block's hash is part of the step key).
MAINLINE_NOTE = """\
MAIN LINE (orientation only. It is the book's chain of results from the theta lifts to the Riemann hypothesis, written in another part of the book; cite in [[lean:…]] tags only names of THIS chapter's source, and add nothing to a statement because of it)"""

MAINLINE_ASK = ("In the Goal section, add one or two sentences on this chapter's place on the main line, as the line "
                "above says it; change nothing else unless a check or an R3 finding below asks for it.")


def mainline_block(headline: str | None, goal_md: str, role: str | None) -> str:
    """The text a book-v2 chapter is given about the main line: its headline and goal (tags become plain names,
    so a chapter never cites another chapter's declarations), and the chapter's own place on it."""
    plain = re.sub(r"\[\[lean:([^\]\s]+)\]\]", lambda m: f"`{m.group(1)}`", goal_md or "").strip()
    out = [MAINLINE_NOTE, f"HEADLINE: {headline or '(none)'}", plain]
    if role:
        out += ["", f"THIS CHAPTER ON THE MAIN LINE: {role}", MAINLINE_ASK]
    return "\n".join(out)


# Book v3: what every chapter is asked to do when it is revised for readers around the remark crosswalk (its
# input, never its instructions: the fingerprint stays the chapters'; the task's hash is part of the step key).
REMARK_TASK = """\
THE TASK (book v3): revise the CURRENT CHAPTER so that a mathematician who has never seen the Lean understands why this chapter exists and what its results mean, while every statement stays exactly as faithful as it is now. Keep the four sections and their order.
- Goal: open with the intuition, in plain words: what this chapter supplies, why the rest of the proof could not do without it, and what would fail if it were missing. Then the main statements, in symbols.
- Key definitions and objects: before each formal definition, say what the object is in standard mathematical terms and why it is there (for example: what a theta lift does, what a Bessel period measures, what a slope of a lattice is), as far as the Lean source shows it.
- Intermediate lemmas: state the results the chapter relies on, each exactly as its Lean statement says, with its tag.
- Main theorem: keep the step-by-step proof; each step cites the result it uses.
THE AUTHOR'S REMARK, in the source above, lists the note's milestones this chapter carries, if any. For each one, add one or two sentences, in the Goal or where the object is defined, saying "milestone k of Alpöge's note" and how this chapter's Lean realizes it, worded by its status: exact: "states"; named: "is the archive's version of"; related: "is related to". Name only milestones listed there, in plain words (never in [[…]] brackets, never one that is not listed), and heed every caution. Never mention people, dates, footnotes, software or companies from the note; the note's idea is motivation, never a claim about the Lean.
Keep everything that is right, including the sentences on the main line. Keep the chapter between 800 and 1,600 words: the intuition replaces repetition, it does not lengthen the chapter."""

REMARK_LINE_TASK = """\
THE TASK (book v3): revise the CURRENT main line so a mathematician who has never seen the Lean follows the idea and the route. Keep the four sections and their order, and every statement exactly as faithful as it is now.
- Goal: open with the remark's central idea, as THE AUTHOR'S REMARK in the source paraphrases it (attributed: "Alpöge's note describes …"): multiplicity, which whole numbers lack, produced by a chain of theta lifts about the square root of the sum's length. Then say which link of the line states or realizes each milestone listed there, worded by its status (exact: "states"; named: "is the archive's version of"; related: "is related to").
- Keep the definitions, the key lemmas and the numbered proof of the Riemann hypothesis link by link, citing the chapter of every result.
Name only milestones listed in the remark section, in plain words (never in [[…]] brackets). Never mention people, dates, footnotes, software or companies from the note. Keep the line between 800 and 1,600 words."""


def remark_task(bundle: Bundle) -> str:
    """The book-v3 task a bundle's revision is given (its hash is part of the chapter's step keys)."""
    return REMARK_LINE_TASK if bundle.slug == MAINLINE_SLUG else REMARK_TASK


# Book v4: the chapters shown now, revised so that no joint of the argument is left to the reader. Like the
# book-v3 task it is part of the input, never of the instructions (the fingerprint stays the chapters'; the
# block's hash is part of the step key).
BEATS = ("Setup", "Key trick", "Why it closes", "Hands on")
EXEMPLARS_PATH = Path(__file__).with_name("few_shot_inevitability.md")
EXEMPLARS_HEAD = ("FOUR CLASSICAL PROOFS IN FOUR BEATS (benchmarks of style and rigour only: textbook mathematics, not "
                  "statements of this archive; never cite, quote or reuse them)")

BEATS_TASK = """\
THE TASK (book v4): revise the CURRENT CHAPTER so that a reader never has to ask "why does that follow?", while every statement stays exactly as faithful as it is now. Keep the four sections and their order, and every sentence that is right, including the sentences on the main line and on the milestones of Alpöge's note (name only milestones listed in THE AUTHOR'S REMARK, each worded by its status, as now).
- Goal: after the opening intuition, add four short paragraphs with these bold labels, in this order. **Setup.** What the chapter's main argument starts from: its objects, and the results it takes from other chapters, by chapter number. **Key trick.** The one idea that makes the argument work, with the tag of the declaration that carries it. **Why it closes.** How that idea gives the main statement, link by link, each link a result stated in this chapter, with its tag. **Hands on.** Which chapters use the result (CHAPTER CONTEXT lists the chapters that build on this one) and what they take from it. One to three sentences each.
- WEAK LINKS, below, lists where the current text leaves a reader behind. Repair each one where it belongs, using only what the source shows. The declarations marked "a joint of the argument" in the source were added for this: state each one you use exactly as its Lean statement says, with its tag.
- Replace a hand-off ("the remaining formal steps are in the source", "named only in the proof body") with the reason, wherever the source shows the step. Keep a hand-off only where the source cuts a proof, and then say what is not shown.
- Define a term in one clause where it first appears, or do not use it.
- Write accented names with their letters (Hörmander, Poincaré, Monge–Ampère), never with LaTeX accent commands.
A beat says only what the Lean shows: the key trick is a step the Lean takes, never an argument of your own. When the Lean packages a result as a named statement whose content the source does not unfold, say so in plain words instead of explaining it.
Keep the chapter between 800 and 2,200 words: the beats and the repairs replace repetition and hand-offs."""

BEATS_LINE_TASK = """\
THE TASK (book v4): revise the CURRENT main line so that every link says why it follows from the one before, while every statement stays exactly as faithful as it is now. Keep the four sections and their order, and every sentence that is right, including the remark's idea and the milestone sentences (name only milestones listed in THE AUTHOR'S REMARK, each worded by its status, as now).
- Goal: after the opening, add four short paragraphs with these bold labels, in this order. **Setup.** What the line starts from, each object with its tag and chapter. **Key trick.** The idea that carries the line, as the current text and the source state it, with the tags of the declarations that carry it. **Why it closes.** How the links join, in the order of the argument, each with its tag and chapter. **Hands on.** What the line hands to the final file. One to four sentences each.
- In the numbered proof of the Riemann hypothesis, every step names the declaration it applies and the declaration that supplies each hypothesis it needs.
- WEAK LINKS, below, lists the joints the current text leaves unexplained. Repair each one where it belongs, using only what the source shows. The declarations marked "a joint of the argument" in the source were added for this: state each one you use exactly as its Lean statement says, with its tag and its chapter.
- Replace a hand-off with the reason, wherever the source shows the step. Keep a hand-off only where the source cuts a proof, and then say what is not shown.
- Write accented names with their letters, never with LaTeX accent commands.
A beat says only what the Lean shows, never an argument of your own. When the Lean packages a result as a named statement whose content the source does not unfold, say so in plain words instead of explaining it.
Keep the line between 900 and 2,200 words."""


@lru_cache(maxsize=1)
def exemplars() -> str:
    return EXEMPLARS_PATH.read_text(encoding="utf-8").strip()


def beats_task(bundle: Bundle) -> str:
    """The book-v4 task a bundle's revision is given: the task, this chapter's weak links, then the four classical
    proofs that set the bar (its hash is part of the chapter's step keys)."""
    from eddie.decompile.weak_links import chapter_block

    task = BEATS_LINE_TASK if bundle.slug == MAINLINE_SLUG else BEATS_TASK
    return f"{task}\n\n{chapter_block(bundle.chapter)}\n\n{EXEMPLARS_HEAD}\n\n{exemplars()}"


def draft_input(bundle: Bundle, *, block: str | None = None) -> str:
    task = f"\n\n{MAINLINE_TASK}" if bundle.slug == MAINLINE_SLUG else ""
    extra = f"\n\n{block}" if block else ""
    return f"{chapter_line(bundle)}\n\n{bundle.render()}{task}{extra}\n\nWrite the chapter now."


# How to repair the problems a second reader most often leaves in place: the check says what is wrong, this says
# what to write instead. Part of the refine's input (never of its instructions), and only when such a problem is there.
REPAIR_HINTS = (
    (re.compile(r"\badds .+ which neither its Lean statement nor anything it cites has"),
     "A labelled block states one declaration and nothing else. Give each tagged declaration its own labelled "
     "statement, exactly as its Lean statement says, and say how it is proved (a case split, the lemma it applies) in "
     "a separate **Proof.** paragraph after the statement."),
    (re.compile(r"\bleaves out .+ which its Lean statement has|names its result without stating it"),
     "State that declaration in full in its own labelled block, with every condition of its Lean statement, even when "
     "another block already has the same statement. Write a condition on a real part in symbols, such as "
     "$0<\\operatorname{Re}(s)<1$: a phrase such as \"in the strip\" does not state it."),
    (re.compile(r"says '\w+', but no declaration it cites has that hypothesis"),
     "In that paragraph, put the [[lean:…]] tag of the declaration whose Lean statement has the hypothesis (or refer "
     "to its labelled statement by number, such as \"Theorem 3\"), or do not use the word."),
    (re.compile(r"\b\d[\d,]* words: a chapter needs"),
     "Cut repetition and long lists of binders. Never cut a hypothesis, and keep every labelled statement complete."),
)


def repair_hints(problems: list[str]) -> list[str]:
    return list(dict.fromkeys(hint for rx, hint in REPAIR_HINTS if any(rx.search(p) for p in problems)))


def refine_input(bundle: Bundle, *, headline: str | None, markdown: str, problems: list[str], warnings: list[str],
                 version: int, block: str | None = None, earlier: list[str] | None = None) -> str:
    checks = [f"- PROBLEM: {p}" for p in problems] + [f"- warning: {w}" for w in warnings[:20]]
    hints = repair_hints(problems)
    if hints:
        checks += ["HOW TO REPAIR THEM"] + [f"- {h}" for h in hints]
    task = f"\n\n{MAINLINE_TASK}" if bundle.slug == MAINLINE_SLUG else ""
    extra = f"\n\n{block}" if block else ""
    kept = ("\n\nEARLIER R3 FINDINGS (fixed in earlier versions of this chapter: make sure the corrected chapter "
            "still gets each one right)\n" + "\n".join(f"- {e}" for e in earlier)) if earlier else ""
    return (f"{chapter_line(bundle)}\n\n{bundle.render()}{task}{extra}\n\n"
            f"CURRENT CHAPTER (version {version})\nHEADLINE: {headline or '(missing)'}\n\n{markdown}\n\n"
            f"AUTOMATIC CHECKS\n" + ("\n".join(checks) if checks else "- none: still read every statement against "
                                     "its Lean source") + kept + "\n\nWrite the review, then the corrected chapter.")


TIGHT = ("\n\nIMPORTANT: the previous reply was cut off at the output limit. Think briefly, keep any ## Review under "
         "120 words, and keep the chapter under 1,200 words.")


def fingerprint() -> str:
    """A short hash of everything that shapes a reply: the version, both instructions, the tight-retry
    note and the raw few-shot file. It is part of every decompile step key, so editing a prompt or a
    style example starts fresh steps instead of silently reusing answers written for the old text."""
    h = hashlib.sha256()
    for part in (DECOMPILE_VERSION, draft_instructions(), refine_instructions(), TIGHT):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    h.update(BANK_PATH.read_bytes())
    return h.hexdigest()[:10]
