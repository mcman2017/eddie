"""Book v4: the places where the book left a reader asking "why does that follow?", as data.

Each weak link is a gap found by reading the shown texts against the Lean ($0, by hand), with what a revision
should write to close it and the declarations ("joints") whose Lean the revision needs in front of it. The
words here are ours: they point at declarations and say what to look for, and every statement of fact in a
chapter still has to come from the Lean those joints add to the source (`bundle.with_joints`). A weak link
never licenses a step the Lean does not take.

Chapter 0 is the main line. The summary is given every link marked `summary`, and `SUMMARY_ASKS`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class WeakLink:
    key: str
    chapters: tuple[int, ...]  # whose text repairs it (0: the main line)
    gap: str  # what a reader cannot see today
    ask: str  # what to write, as far as the source shows it
    joints: tuple[str, ...] = ()  # declarations added to those bundles
    summary: bool = True  # also told to the summary's writer


LINKS: tuple[WeakLink, ...] = (
    WeakLink(
        key="landau",
        chapters=(0, 2),
        gap="The step from a ceiling on windows to the absence of zeros is applied in one line. A reader cannot see why "
            "a one-sided bound on a sum over primes forbids zeros.",
        ask="Explain Landau's step as the joints state it, lemma by lemma: what `Deduction.PoleData` records about the "
            "transform of the smoothed sum (where it is a Laplace integral, where it is differentiable, and what it has "
            "at each point of the zero set); what `Deduction.landau_coeff` and `Deduction.landau_kernel_max` say about "
            "its Taylor coefficients at a real point; the bound `Deduction.landau_window_key` draws from the window "
            "hypothesis; the growth `Deduction.landau_pole_asym` forces near a pole; the contradiction "
            "`Deduction.landau_window_contra` between the two; and how `Deduction.landau_window` and "
            "`Deduction.lemmaL` conclude. State each lemma you use as its Lean statement says, with its tag.",
        joints=("Deduction.ZeroFree", "Deduction.WindowHyp", "Deduction.lemmaL", "Deduction.PoleData",
                "Deduction.poleData", "Deduction.landau_window", "Deduction.landau_coeff", "Deduction.landau_kernel_max",
                "Deduction.landau_window_key", "Deduction.landau_pole_asym", "Deduction.landau_window_contra",
                "Deduction.windowHyp_of_rpow"),
    ),
    WeakLink(
        key="shape",
        chapters=(0,),
        gap="The smoothed sum subtracts a multiple of x log x and adds a multiple of x, and no text says why those terms.",
        ask="Where the smoothed sum is defined, say what `Deduction.mellin_Gchi_modOne` states about its Mellin "
            "transform for the trivial character, and read off the formula which terms the subtraction removes, so "
            "that the points Landau's step looks at are the zeros. Compare `Deduction.G` and `Deduction.ramp` with "
            "the book's smoothed sum term by term before calling them the same function.",
        joints=("Deduction.ramp", "Deduction.G", "Deduction.Gchi", "Deduction.mellin_Gchi_modOne",
                "Deduction.mellin_Gchi_of_ne_one"),
    ),
    WeakLink(
        key="discharge",
        chapters=(0, 2),
        gap="The texts call the junction theorems conditional and then conclude. A reader cannot see which declaration "
            "supplies the hypothesis.",
        ask="Say it exactly as the joints show: which hypothesis `UpperTheory.FinalTheorems.everyCharacter_of_row` "
            "takes, which declaration `UpperTheory.FinalTheorems.everyCharacter` applies it to, and where "
            "`everyCharacter_of_row` sends that hypothesis (the window statement through `UpperTheory.One.vwin_of_row`, "
            "and the literature statements). Where a proof body is not shown, say where it lives.",
        joints=("UpperTheory.FinalTheorems.everyCharacter", "UpperTheory.FinalTheorems.everyCharacter_of_row",
                "UpperTheory.Gal.Int.galoisLocalGlobalStrong_recParameter", "UpperTheory.One.vwin_of_row",
                "UpperTheory.Top.VWin", "UpperTheory.LiteratureTheorems.every_character_of_literature_of_vWin",
                "UpperTheory.GalStar.Row0b"),
    ),
    WeakLink(
        key="bridge",
        chapters=(0, 2),
        gap="The overview states a chain of theta lifts and, separately, the ceiling. No sentence says how the first "
            "yields the second.",
        ask="Name the route the source shows between them: the declarations on the path from the junction theorem "
            "through `UpperTheory.Lit.nonempty_hyps_definite_side_of_closed_bound` to the lift theorems are in the "
            "source. Say in a sentence or two what each link concludes from the one before, exactly as its statement "
            "says, and say plainly where a statement is a named package whose content the source does not unfold.",
        joints=("UpperTheory.Lit.nonempty_hyps_definite_side_of_closed_bound",
                "UpperTheory.Lit.every_character_of_theta_integrals_local_matching",
                "UpperTheory.Top.zeroFreeAll_of_topG", "UpperTheory.Comparison₂.formB",
                "UpperTheory.Comparison₂.level_gm_le_on_family_scales"),
    ),
    WeakLink(
        key="length",
        chapters=(0, 1),
        gap="The chain's length is fixed between a square root and twice it, and no text defines the quantity under "
            "the root or says why that length.",
        ask="Define every symbol of `GlobalTheory.EX.RankVal` from the joints and state the size windows it imposes. "
            "Give a reason for the length only as far as the source states one; otherwise say that the Lean fixes "
            "the length by this definition, and keep the note's description of it attributed to the note.",
        joints=("Formalism.BasicNotions.Scale", "Formalism.BasicNotions.Scale.delta1", "Formalism.BasicNotions.Ranks",
                "GlobalTheory.EX.TOv", "GlobalTheory.EX.nWv"),
    ),
    WeakLink(
        key="endings",
        chapters=(0, 2, 3, 20),
        gap="Two chapters each reduce the zero statements to nonvanishing right of the critical line, and no text "
            "says they are the same reflection, or which one the final file applies.",
        ask="Say which declaration the final file applies (`rhOfAll`, `allChi`), and that `Claim.strip` and "
            "`Claim.zeta` prove the same reductions from a statement with the same content. Explain the reflection "
            "once, as the joints state it: what `Claim.prim_reflect` gives for a zero of a primitive character in the "
            "strip, what `Claim.prim_zero` gives for any character, and how nonvanishing right of the line then "
            "places a zero.",
        joints=("Claim.HalfPlane", "Claim.Strip", "Claim.Zeta", "Claim.strip", "Claim.zeta", "Claim.prim_reflect",
                "Claim.prim_zero", "Formalism.VW.critLine", "Formalism.VW.rh_of_every", "Formalism.VW.rh_of_right",
                "rhOfAll", "allChi"),
    ),
    WeakLink(
        key="ceiling-credit",
        chapters=(5,),
        gap="The summary credits this chapter with proving the ceiling on windows. Its Lean defines that inequality "
            "and proves the restriction window; the ceiling for every level is proved in another chapter.",
        ask="Say what this chapter proves (`Formalism.MainNotions.G.GramWindowAlt.restWinE_proved`), what it only "
            "defines (the ceiling inequality on windows), and which chapter proves the ceiling for every level "
            "(`UpperTheory.Comparison₂.level_gm_le_on_family_scales`). Say why the restriction window matters to "
            "the proof only as the statements show.",
        joints=("Formalism.MainNotions.G.GramWindowAlt.restWinE_proved",
                "UpperTheory.Comparison₂.level_gm_le_on_family_scales", "Formalism.HC.zeroFreeOn_of_tiedWin_cyc"),
    ),
    WeakLink(
        key="injectivity",
        chapters=(15,),
        gap="The scalar formula and the injective adjoint are stated side by side. The text omits why the first gives "
            "the second, which is this chapter's own idea.",
        ask="Make the key trick explicit as the joints state it: what `GlobalTheory.LiftRows.BForm` says the lift "
            "composed with its adjoint does, what `GlobalTheory.LiftRows.UpInj` asks for, and that "
            "`GlobalTheory.Core.Rk.upInj_of_bForm` derives the second from the first. Say what makes the scalar "
            "nonzero only as the statements show.",
        joints=("GlobalTheory.LiftRows.BForm", "GlobalTheory.LiftRows.UpInj", "GlobalTheory.Core.Rk.upInj_of_bForm",
                "GlobalTheory.ChainScalar.bForm", "GlobalTheory.T.thetaChain_steps_positive_multiple_of_LValue"),
    ),
)

# Terms a chapter uses without saying what they are (found by reading the shown versions).
JARGON: dict[int, tuple[str, ...]] = {
    1: ("EvG", "large₂", "jets at two", "canonical columns"),
    2: ("the Landau form for every level",),
    6: ("family class", "closedness"),
    10: ("leaf depth", "run data"),
    12: ("first pass", "second pass", "membership"),
    16: ("the six hypotheses", "both rows"),
    18: ("Given", "the reduced tower"),
}

# What only the summary can repair: its own structure.
SUMMARY_ASKS: tuple[tuple[str, str], ...] = (
    ("order", "The steps follow the chapters' order, which is the order in which the Lean is built, not the order of "
              "the argument: several steps use a later one. In the overview, state the logical route in proof order, a "
              "clause per link with its chapter: the smoothed sum, the ranks and the chain's length, the theta lifts "
              "and their positivity, the ceiling on windows, Landau's step, the junction and EveryCharacter, the "
              "reflection to the critical line, the Riemann hypothesis. Then say that the steps below follow the "
              "chapters' order."),
    ("formula", "A step's key formula must be the statement its four beats are about, not another declaration of the "
                "chapter. A formula has a relation in it. When the Lean packages the result as a named statement whose "
                "content the material does not unfold, write the name and say in the Setup beat that it is a named "
                "statement."),
    ("uses", "A step's Uses line lists every chapter of its BUILDS ON list whose result the step's text relies on, "
             "not only the first."),
)


def for_chapter(chapter: int) -> list[WeakLink]:
    return [x for x in LINKS if chapter in x.chapters]


def joints_for(chapter: int) -> list[str]:
    """The declarations a chapter's bundle is given, in the order its weak links name them."""
    return list(dict.fromkeys(n for x in for_chapter(chapter) for n in x.joints))


def all_joints() -> list[str]:
    return list(dict.fromkeys(n for x in LINKS for n in x.joints))


def chapter_block(chapter: int) -> str:
    """The WEAK LINKS section of a chapter's task (the main line: chapter 0)."""
    lines = ["WEAK LINKS (found by reading this text against the Lean; repair each one where it belongs)"]
    links = for_chapter(chapter)
    for x in links:
        lines.append(f"- {x.gap} {x.ask}")
    terms = JARGON.get(chapter)
    if terms:
        lines.append("- Terms the current text uses without saying what they are: " + "; ".join(terms)
                     + ". Define each in one clause where it first appears, from its Lean definition, or drop it.")
    if len(lines) == 1:
        lines.append("- None was recorded for this chapter beyond the four beats: say who uses its result and why, and "
                     "replace hand-offs with reasons.")
    return "\n".join(lines)


def summary_block() -> str:
    """What the summary's writer is told: its own structural repairs, then every link the chapters repaired."""
    lines = ["WEAK LINKS (what the last summary left a reader asking; each is repaired in the chapters and the main line "
             "you are given, so say it here only as they now say it)"]
    lines += [f"- {text}" for _key, text in SUMMARY_ASKS]
    for x in LINKS:
        if x.summary:
            where = ", ".join("the main line" if c == 0 else f"Chapter {c}" for c in x.chapters)
            lines.append(f"- ({where}) {x.gap}")
    return "\n".join(lines)


def sha() -> str:
    """Identity of the whole list (part of the summary's inputs: a changed list starts a fresh summary step)."""
    data = repr((LINKS, sorted(JARGON.items()), SUMMARY_ASKS)).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:12]
