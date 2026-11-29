"""The decompiler's pure parts, offline and fast: the math splitter (shared rules with the UI), the
reply parser, the checks a chapter must pass, the provider locks, and the Mathlib index.

Every Lean-looking string below is synthetic, written for these tests."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from eddie.config import ConfigError, load_settings
from eddie.decompile.bundle import Bundle, MathlibDecl, SourceDecl
from eddie.decompile.checks import KatexChecker, KatexUnavailable, check_doc
from eddie.decompile.latex import blocks, math_segments, prose_text, split_math, tex_problems
from eddie.decompile.mathlib import MathlibIndex, build_refs
from eddie.decompile.parse import SECTIONS, parse_reply, strip_reasoning
from eddie.decompile.prompts import draft_instructions, few_shot_bank, refine_instructions
from eddie.decompile.provider import check_lock, resolve_provider, settings_for

ROOT = Path(__file__).resolve().parent.parent


def kinds(text: str) -> list[tuple[str, str]]:
    return [(s.kind, s.text) for s in split_math(text)]


# --- the splitter ---------------------------------------------------------------------------------


def test_inline_and_display_math_split_out_of_text():
    assert kinds("Let $s \\in \\mathbb{C}$ be given.") == [("text", "Let "), ("inline", "s \\in \\mathbb{C}"), ("text", " be given.")]
    assert kinds("so\n$$\nx^2\n$$\ndone") == [("text", "so\n"), ("display", "\nx^2\n"), ("text", "\ndone")]


def test_dollar_amounts_never_become_math():
    assert [s.kind for s in split_math("costs $5 and $10 here")] == ["text", "stray", "text", "stray", "text"]
    assert kinds("price \\$5") == [("text", "price $5")]
    assert kinds("a $x$5 b") == [("text", "a "), ("stray", "$"), ("text", "x"), ("stray", "$"), ("text", "5 b")]


def test_code_spans_are_opaque_and_escapes_do_not_close_math():
    assert kinds("see `$x$` here") == [("text", "see "), ("code", "$x$"), ("text", " here")]
    assert kinds("$a \\$ b$") == [("inline", "a \\$ b")]
    assert kinds("$$a \\$$ b$$") == [("display", "a \\$$ b")]


def test_unclosed_math_is_stray():
    assert ("stray", "$$") in kinds("open $$ x")
    _, problems = math_segments("A $x but never closed.")
    assert any("stray $" in p for p in problems)


def test_blocks_split_on_blank_lines_only():
    assert blocks("a\nb\n\n  \nc") == ["a\nb", "c"]


@pytest.mark.parametrize(
    "tex,needle",
    [("\\frac{1}{2", "unclosed {"), ("x}", "no matching {"), ("\\left( x", "\\left and \\right"),
     ("\\begin{aligned} x \\end{cases}", "does not close"), ("\\begin{tikzpicture}\\end{tikzpicture}", "not allowed"),
     ("\\href{u}{x}", "forbidden macro"), ("   ", "empty formula")],
)
def test_tex_problems(tex, needle):
    assert any(needle in p for p in tex_problems(tex)), tex_problems(tex)


def test_sound_tex_has_no_problems():
    assert tex_problems("\\left( \\sum_{k=1}^{n} k \\right) = \\frac{n(n+1)}{2} \\quad \\{x\\}") == []
    assert tex_problems("\\leftarrow \\rightarrow \\Leftrightarrow") == []


def test_prose_text_drops_math_and_code():
    assert "12 declarations" not in prose_text("$12 declarations$ and `12 declarations`")


def test_the_renderer_mirrors_the_splitter():
    """MathProse.tsx must follow latex.py's rules: the same helpers, the same ASCII-digit closing rule."""
    tsx = (ROOT / "web/src/MathProse.tsx").read_text()
    for needle in ("function displayClose", "function inlineClose", "export function splitMath", "const DIGIT = /[0-9]/",
                   "trust: false", "throwOnError: false"):
        assert needle in tsx, needle


# --- parsing replies ------------------------------------------------------------------------------


def reply(*, review: bool = False, extra: str = "") -> str:
    body = "\n\n".join(f"## {t}\n\nText of {t.lower()} with $x = 1$ and **Theorem 1.** [[lean:Demo.main]] holds." for t in SECTIONS)
    head = "## Review\n\n- fixed a quantifier\n\n" if review else ""
    return f"{head}HEADLINE: A demo chapter\n\n{body}{extra}"


def test_parse_reads_the_headline_and_the_four_sections():
    doc = parse_reply(reply())
    assert doc.headline == "A demo chapter" and [t for t, _ in doc.sections] == list(SECTIONS) and not doc.problems
    assert doc.markdown.startswith(f"## {SECTIONS[0]}") and "HEADLINE" not in doc.markdown


def test_refine_review_is_split_off_and_never_stored_in_the_chapter():
    doc = parse_reply(reply(review=True), refine=True)
    assert doc.review == "- fixed a quantifier" and "Review" not in doc.markdown and not doc.problems
    assert "no ## Review" in " ".join(parse_reply(reply(), refine=True).warnings)


def test_reasoning_blocks_and_fences_are_dropped():
    text = "<think>scratch work $$ unbalanced</think>\n" + reply()
    assert strip_reasoning(text).lstrip().startswith("HEADLINE")
    assert parse_reply("<think>never closed\n" + reply()).headline == "A demo chapter"
    assert parse_reply("```markdown\n" + reply() + "\n```").headline == "A demo chapter"


def test_missing_sections_and_headline_are_problems():
    doc = parse_reply("## Mathematical Goal & Intuition\n\nonly this")
    assert "no HEADLINE: line" in doc.problems
    assert sum("missing section" in p for p in doc.problems) == 3
    assert doc.sections[0][0] == SECTIONS[0]  # "&" and capitals still match


# --- checks ---------------------------------------------------------------------------------------


def bundle() -> Bundle:
    decl = SourceDecl(label="L1", id=7, name="Demo.main", kind="theorem", module="Main", path="Main.lean", lines=(1, 1),
                      chapter=2, chapter_title="Demo", role="final theorem", imported=False,
                      text="theorem Demo.main : ∀ s : ℂ, riemannZeta s = 0 → s.re = 1 / 2 := Demo.step", truncated=False,
                      context=None)
    math = MathlibDecl(label="M1", name="riemannZeta", kind="def", path="Mathlib/Z.lean", line=3, doc="zeta", text="def riemannZeta")
    return Bundle(slug="demo", chapter=2, chapters=2, title="Demo", tier_label="Summit", act="Act IV", profile="local",
                  budget_bytes=42_000, decls=[decl], mathlib=[math], mathlib_rev="abc", mathlib_missing=[], builds_on=[],
                  feeds=[], key_order=["Demo.main"])


def good_text(words: int = 160) -> str:
    filler = " ".join(["word"] * words)
    secs = [
        f"## {SECTIONS[0]}\n\nWe show $\\zeta(s) = 0 \\implies \\operatorname{{Re}}(s) = \\tfrac{{1}}{{2}}$. {filler}",
        f"## {SECTIONS[1]}\n\n**Definition 1.** [[lean:riemannZeta]] The zeta function $\\zeta$. {filler}",
        f"## {SECTIONS[2]}\n\nNothing intermediate. {filler}",
        f"## {SECTIONS[3]}\n\n**Theorem 2.** [[lean:Demo.main]] For all $s$,\n\n$$\n\\zeta(s) = 0 \\implies \\operatorname{{Re}}(s) = \\tfrac{{1}}{{2}}.\n$$\n\n{filler}",
    ]
    return "HEADLINE: Zeros sit on the line\n\n" + "\n\n".join(secs)


def test_a_sound_chapter_passes():
    rep = check_doc(parse_reply(good_text()), bundle(), katex=None, require_katex=False)
    assert rep.ok, rep.problems
    assert rep.stats["tags"] == 2 and rep.stats["formulas"] >= 3


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda t: t.replace("[[lean:Demo.main]]", "[[lean:Demo.invented]]"), "not a declaration in this chapter's source"),
        (lambda t: t.replace("[[lean:Demo.main]]", "[[lean:Example.main]]"), "style-example tag"),
        (lambda t: t.replace("**Theorem 2.** [[lean:Demo.main]]", "**Theorem 2.**"), "has no [[lean:…]] tag"),
        (lambda t: t.replace("Nothing intermediate.", "It gates 675,612 declarations."), "graph statistics"),
        (lambda t: t.replace("Nothing intermediate.", "That is 84.6% of the proof."), "a percentage"),
        (lambda t: t.replace("Nothing intermediate.", "As Claude said."), "may not appear"),
        (lambda t: t.replace("Nothing intermediate.", "It costs $5 to run."), "stray $"),
        (lambda t: t.replace("\\tfrac{1}{2}.\n$$", "\\tfrac{1}{2.\n$$"), "unclosed {"),
        (lambda t: t.replace("word", ""), "words: a chapter needs"),
    ],
)
def test_each_check_blocks_its_problem(mutate, needle):
    rep = check_doc(parse_reply(mutate(good_text())), bundle(), katex=None, require_katex=False)
    assert any(needle in p for p in rep.problems), rep.problems


def test_plain_backticks_only_warn_and_primitives_pass():
    text = good_text().replace("Nothing intermediate.", "Uses `Prop`, `ℂ`, `.re`, `NeZero` and `Demo.helper`.")
    rep = check_doc(parse_reply(text), bundle(), katex=None, require_katex=False)
    assert rep.ok, rep.problems
    assert [w for w in rep.warnings if "`" in w] == ["`Demo.helper` is not a declaration of this chapter's source"]


def test_a_missing_katex_check_is_a_problem_unless_waived():
    rep = check_doc(parse_reply(good_text()), bundle(), katex=None, require_katex=True)
    assert any("KaTeX check did not run" in p for p in rep.problems)


def _katex() -> KatexChecker:
    try:
        return KatexChecker.find(ROOT)
    except KatexUnavailable as exc:
        pytest.skip(str(exc))


def test_katex_rejects_what_the_page_could_not_render():
    k = _katex()
    errors = k.check([("\\zeta(s) = 0", False), ("\\frac{1}{2", True), ("\\notarealmacro{x}", False)])
    assert [i for i, _ in errors] == [1, 2]
    rep = check_doc(parse_reply(good_text().replace("\\zeta$.", "\\zeta \\notarealmacro$.")), bundle(), katex=k)
    assert any("KaTeX cannot render" in p for p in rep.problems)


# --- the prompts and the few-shot bank ------------------------------------------------------------


def test_the_few_shot_bank_is_sound_style_only_and_renders():
    bank = few_shot_bank()
    assert bank.count("## Example") == 5
    tags = re.findall(r"\[\[lean:([^\]]+)\]\]", bank)
    assert tags and all(t.startswith("Example.") for t in tags)
    for real in ("allChi", "rhOfAll", "critLine", "riemannHypothesis", "everyCharacter"):
        assert real not in bank
    formulas, problems = math_segments(bank)
    assert len(formulas) > 40 and problems == []
    try:
        k = KatexChecker.find(ROOT)
    except KatexUnavailable:
        return
    assert k.check([(f.text, f.kind == "display") for f in formulas]) == []


def test_instructions_carry_the_rules_and_the_review_limit():
    d, r = draft_instructions(), refine_instructions()
    for text in (d, r):
        assert text.startswith("EDDIE-DECOMPILE") and "No statistics" in text
        assert "No invented steps" in text and "[[lean:" in text and "Mathlib" in text
        assert all(f"## {s}" in text for s in SECTIONS)
    assert "STYLE EXAMPLES" in d and "STYLE EXAMPLES" not in r
    assert "at most 250 words" in r and "## Review" in r


# --- provider locks -------------------------------------------------------------------------------


def test_only_the_command_line_can_choose_ember():
    assert resolve_provider(None, {}) == "gemma4"
    assert resolve_provider("local", {}) == resolve_provider(None, {"EDDIE_PROVIDER": "local"}) == "gemma4"  # its old name
    assert resolve_provider(None, {"EDDIE_PROVIDER": "mock"}) == "mock"
    assert resolve_provider("ember", {}) == "ember"
    with pytest.raises(ConfigError, match="only with --provider ember"):
        resolve_provider(None, {"EDDIE_PROVIDER": "ember"})
    with pytest.raises(ConfigError):
        resolve_provider("paid", {})


@pytest.mark.parametrize(
    "env,held",
    [({}, True), ({"META_API_KEY": "x"}, False), ({"EDDIE_ALLOW_LIVE_EMBER": "true"}, False), ({"EDDIE_BACKEND": "ember"}, False)],
)
def test_a_local_run_refuses_live_ember_material(env, held):
    with pytest.raises(ConfigError, match="refuses to run while live Ember material"):
        check_lock("local", env, key_held=held)
    check_lock("ember", env, key_held=held)  # the Ember provider has its own (existing) live guards


def test_local_maps_to_the_dgx_backend_and_never_allows_live_ember():
    env = {**os.environ, "EDDIE_ALLOW_LIVE_EMBER": "true", "DGX_TEXT_BASE_URL": "http://gateway.invalid/v1"}
    s = settings_for(load_settings(env), "local")
    assert s.backend == "dgx" and s.allow_live_ember is False
    with pytest.raises(ConfigError, match="DGX_TEXT_BASE_URL"):
        settings_for(load_settings({**os.environ}), "local")
    assert settings_for(load_settings({**os.environ}), "mock").backend == "mock"
    # the gemma4 label is a fact: another local model is refused before anything runs
    with pytest.raises(ConfigError, match="needs a gemma4 model"):
        settings_for(load_settings({**env, "DGX_TEXT_MODEL": "qwen3.6:27b"}), "gemma4")


def test_the_cli_refuses_the_canonical_database_and_a_waived_katex_outside_mock(tmp_path, monkeypatch):
    from eddie.cli import main

    canonical = Path(os.environ["EDDIE_DATA_DIR"]) / "state" / "eddie_artifacts.sqlite"
    assert main(["decompile", "run", "--provider", "mock", "--chapters", "1", "--db", str(canonical)]) == 2
    assert main(["decompile", "run", "--provider", "ember", "--chapters", "1", "--db", str(tmp_path / "p.sqlite")]) == 2
    assert main(["decompile", "run", "--provider", "mock", "--chapters", "1", "--passes", "9",
                 "--db", str(tmp_path / "p.sqlite")]) == 2
    monkeypatch.setenv("DGX_TEXT_BASE_URL", "http://gateway.invalid/v1")
    assert main(["decompile", "run", "--provider", "local", "--no-katex", "--chapters", "1",
                 "--db", str(tmp_path / "p.sqlite")]) == 2
    assert not canonical.exists()


# --- Mathlib references ---------------------------------------------------------------------------

SYNTHETIC_MATHLIB = {
    "Mathlib/NumberTheory/LSeries/Demo.lean": """namespace DemoChar

/-- The demo L-function. -/
noncomputable def LFunction (χ : Nat) (s : Nat) : Nat := χ + s

/-- A functional equation, stated for the demo. -/
theorem LFunction_one_sub (χ : Nat) (s : Nat) : LFunction χ s = LFunction χ s := rfl

end DemoChar

/-- A formal demo statement. -/
def DemoHypothesis : Prop :=
  ∀ s : Nat, s = s
""",
    "Mathlib/NumberTheory/LSeries/Other.lean": """namespace OtherChar

def LFunction (n : Nat) : Nat := n

end OtherChar
""",
}


def test_mathlib_refs_are_parsed_with_eddies_own_parser(tmp_path):
    src = tmp_path / "src"
    for rel, text in SYNTHETIC_MATHLIB.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    info = build_refs(src, tmp_path / "refs.json", rev="f" * 40)
    assert info["files"] == 2 and info["decls"] >= 4
    payload = json.loads((tmp_path / "refs.json").read_text())
    entry = payload["entries"]["DemoHypothesis"]
    assert entry["doc"] == "A formal demo statement." and "∀ s : Nat, s = s" in entry["text"]  # a definition in full
    theorem = payload["entries"]["DemoChar.LFunction_one_sub"]
    assert ":=" not in theorem["text"]  # a theorem: its statement only
    idx = MathlibIndex(payload["rev"], payload["entries"])
    assert idx.lookup("DemoHypothesis")["name"] == "DemoHypothesis"
    assert idx.lookup("χ.LFunction_one_sub")["name"] == "DemoChar.LFunction_one_sub"  # unique by its last parts
    assert idx.lookup("LFunction") is None  # two candidates and no open namespace: unsure
    assert idx.lookup("LFunction", opens=["DemoChar"])["name"] == "DemoChar.LFunction"
    assert idx.lookup("Nat") is None


def test_the_prompt_fingerprint_covers_the_instructions_and_the_style_bank(tmp_path, monkeypatch):
    """Step keys carry it, so tuning a prompt or a style example never reuses answers written for the old text."""
    from eddie.decompile import prompts

    before = prompts.fingerprint()
    assert before == prompts.fingerprint() and len(before) == 10
    bank = tmp_path / "bank.md"
    bank.write_bytes(prompts.BANK_PATH.read_bytes() + b"\nOne more example.\n")
    monkeypatch.setattr(prompts, "BANK_PATH", bank)
    assert prompts.fingerprint() != before
    monkeypatch.undo()
    assert prompts.fingerprint() == before
    monkeypatch.setattr(prompts, "TIGHT", prompts.TIGHT + " Shorter.")
    assert prompts.fingerprint() != before


def test_labels_and_short_names_become_full_names():
    from eddie.decompile.tags import normalize, resolver

    b = bundle()
    table = resolver(b)
    text, n = normalize("By [[lean:L1]], [[lean:main]], [[lean:M1]] and [[lean:Demo.main]]; not [[lean:L9]].", table)
    assert n == 3
    assert text == "By [[lean:Demo.main]], [[lean:Demo.main]], [[lean:riemannZeta]] and [[lean:Demo.main]]; not [[lean:L9]]."


def test_a_statement_may_not_add_a_hypothesis_its_lean_lacks():
    text = good_text().replace("**Theorem 2.** [[lean:Demo.main]] For all $s$,",
                               "**Theorem 2.** [[lean:Demo.main]] For every primitive character and all $s$,")
    rep = check_doc(parse_reply(text), bundle(), katex=None, require_katex=False)
    assert not rep.ok and any("says 'primitive'" in p for p in rep.problems), rep.problems


def test_fidelity_slips_block_a_version():
    rh = MathlibDecl(label="M2", name="RiemannHypothesis", kind="def", path="Mathlib/Z.lean", line=9, doc=None,
                     text="def RiemannHypothesis : Prop := ∀ (s : ℂ) (_ : riemannZeta s = 0) (_ : ¬∃ n : ℕ, s = -2 * (n + 1)) "
                          "(_ : s ≠ 1), s.re = 1 / 2")
    b = bundle()
    b.mathlib.append(rh)

    def problems(text: str) -> list[str]:
        return check_doc(parse_reply(text), b, katex=None, require_katex=False).problems

    base = good_text()
    assert problems(base) == []
    primitive = base.replace("Nothing intermediate.", "By [[lean:Demo.main]], every primitive character works.")
    assert any("says 'primitive'" in p for p in problems(primitive))
    equiv = base.replace("Nothing intermediate.", "This is equivalent to the claim of [[lean:Demo.main]].")
    assert any("claims an equivalence" in p for p in problems(equiv))
    zeros = base.replace("Nothing intermediate.", "The trivial zeros $s = -2n$ are excluded [[lean:RiemannHypothesis]].")
    assert any("-2(n+1)" in p for p in problems(zeros))
    fine = base.replace("Nothing intermediate.", "The trivial zeros $s = -2(n+1)$ are excluded [[lean:RiemannHypothesis]].")
    assert problems(fine) == []


def test_projection_tags_cite_the_declaration():
    from eddie.decompile.tags import normalize, resolver

    text, n = normalize("Its second part [[lean:Demo.main.2.1]] and [[lean:main.1]].", resolver(bundle()))
    assert n == 2 and text == "Its second part [[lean:Demo.main]] and [[lean:Demo.main]]."


def test_a_lone_first_line_is_the_headline():
    doc = parse_reply(reply().replace("HEADLINE: A demo chapter", "A demo chapter, unlabelled"))
    assert doc.headline == "A demo chapter, unlabelled" and "no HEADLINE: line" not in doc.problems
    assert any("without its HEADLINE: label" in w for w in doc.warnings)


def _round3_bundle() -> Bundle:
    b = bundle()
    every = SourceDecl(label="L2", id=8, name="Demo.Every", kind="def", module="M", path="M.lean", lines=(3, 3), chapter=2,
                       chapter_title="Demo", role="definition", imported=False, text="def Demo.Every : Prop := ∀ n : ℕ, n = n",
                       truncated=False, context=None)
    crit = SourceDecl(label="L3", id=9, name="Demo.crit", kind="theorem", module="M", path="M.lean", lines=(5, 6), chapter=2,
                      chapter_title="Demo", role="lemma", imported=False,
                      text="theorem Demo.crit (h : Demo.Every) (s : ℂ) : s.re = 1 / 2 := by\n  sorry", truncated=False, context=None)
    gamma = MathlibDecl(label="M2", name="Demo.gammaFactor", kind="def", path="Mathlib/G.lean", line=1, doc=None,
                        text="def gammaFactor (s : ℂ) := if True then Gammaℝ s else Gammaℝ (s + 1)")
    b.decls += [every, crit]
    b.mathlib.append(gamma)
    return b


def test_statements_in_full_with_their_named_hypotheses_and_real_gamma():
    b = _round3_bundle()

    def problems(extra: str) -> list[str]:
        text = good_text().replace("Nothing intermediate.", extra + "\n\nNothing intermediate.")  # its own paragraph
        return check_doc(parse_reply(text), b, katex=None, require_katex=False).problems

    assert any("names its result without stating it" in p for p in problems("**Lemma 9.** [[lean:Demo.crit]]"))
    assert any("drops its hypothesis Demo.Every" in p for p in problems(
        "**Lemma 9.** [[lean:Demo.crit]] For every $s \\in \\mathbb{C}$ we have $\\operatorname{Re}(s) = \\tfrac12$."))
    assert problems("**Lemma 9.** [[lean:Demo.crit]] Assume Every [[lean:Demo.Every]]. For every $s \\in \\mathbb{C}$ we have "
                    "$\\operatorname{Re}(s) = \\tfrac12$.") == []
    assert any("Γ_ℝ" in p for p in problems("**Definition 9.** [[lean:Demo.gammaFactor]] It is $\\Gamma(s)$ or $\\Gamma(s+1)$."))
    assert problems("**Definition 9.** [[lean:Demo.gammaFactor]] It is $\\Gamma_{\\mathbb{R}}(s)$ or "
                    "$\\Gamma_{\\mathbb{R}}(s+1)$.") == []


def test_a_version_that_fails_todays_checks_is_never_shown(tmp_path):
    import sqlite3

    from eddie.decompile.store import ProofStore, latest_passing, passing_slugs

    b = _round3_bundle()
    store = ProofStore(tmp_path / "preview.sqlite")
    store.put_bundle(b.sha256, b.slug, b.profile, b.to_json())

    def add(text: str) -> None:
        doc = parse_reply(text)
        store.add_version(slug=b.slug, chapter=b.chapter, title=b.title, pass_=1, status="passing", source="mock", provider="mock",
                          backend="mock", model="mock", headline=doc.headline, proof_md=doc.markdown, review_md=None,
                          problems=[], warnings=[], stats={}, bundle_sha256=b.sha256, step_key=None, call_id=None,
                          response_id=None, finish="completed", input_tokens=1, output_tokens=1, reasoning_tokens=0,
                          cost_nano=0, shadow_nano=0, latency_ms=1, prompt_version="test")

    good = good_text()
    stale = good.replace("Nothing intermediate.", "**Lemma 9.** [[lean:Demo.crit]] For every $s \\in \\mathbb{C}$ we "
                         "have $\\operatorname{Re}(s) = \\tfrac12$.\n\nNothing intermediate.")  # drops (h : Demo.Every)
    add(good)
    add(stale)  # stored as passing under older, looser checks
    con = sqlite3.connect(tmp_path / "preview.sqlite")
    con.row_factory = sqlite3.Row
    assert latest_passing(con, b.slug)["version"] == 1 and passing_slugs(con) == {b.slug}
    con.execute("DELETE FROM proof_chapters WHERE version = 1")
    assert latest_passing(con, b.slug) is None and passing_slugs(con) == set()


def _facts_bundle() -> Bundle:
    b = bundle()

    def decl(label: str, i: int, name: str, kind: str, text: str) -> SourceDecl:
        return SourceDecl(label=label, id=i, name=name, kind=kind, module="M", path="M.lean", lines=(i, i), chapter=2,
                          chapter_title="Demo", role="lemma", imported=False, text=text, truncated=False, context=None)

    b.decls += [
        decl("L4", 10, "Demo.Half", "def", "def Demo.Half : Prop :=\n  ∀ (s : ℂ), 1 / 2 < s.re → s ≠ 1 → Demo.f s ≠ 0"),
        decl("L5", 11, "Demo.Strip", "def", "def Demo.Strip : Prop :=\n  ∀ (s : ℂ), 0 < s.re → s.re < 1 → Demo.f s = 0 → s.re = 1 / 2"),
        decl("L6", 12, "Demo.strip", "theorem", "theorem strip (h : Half) : Strip := by\n  intro s h0 h1 hz\n  exact absurd hz (h s (by linarith) (by simp))"),
    ]
    return b


def _section_problems(b: Bundle, lemmas: str = "Nothing intermediate.", proof_note: str = "") -> list[str]:
    text = good_text().replace("Nothing intermediate.", lemmas + "\n\nNothing intermediate.")
    if proof_note:
        text = text.replace("\\tfrac{1}{2}.\n$$\n\n", "\\tfrac{1}{2}.\n$$\n\n" + proof_note + "\n\n")
    return check_doc(parse_reply(text), b, katex=None, require_katex=False).problems


def test_real_part_conditions_must_be_the_ones_the_lean_states():
    from eddie.decompile.checks import re_facts_lean, re_facts_text

    assert re_facts_lean("∀ s, 0 < s.re → s.re < 1 → f s = 0 → s.re = 1 / 2 ∧ (1 / 2 : ℝ) < z.re ∧ 0 < re w") == {
        (">", "0"), ("<", "1"), ("=", "1/2"), (">", "1/2")}
    assert re_facts_text("with $0 < \\operatorname{Re}(s) < 1$, $\\Re(1-s) \\ge \\tfrac12$ and $\\mathrm{Re}\\,s \\neq \\frac{1}{2}$") \
        >= {(">", "0"), ("<", "1"), ("≥", "1/2")}
    assert re_facts_text("its zeros lie on the critical line") == {("=", "1/2")}

    b = _facts_bundle()
    wrong = "* **Half:** For every $s$ with $0 < \\operatorname{Re}(s) < 1$, $f(s) \\neq 0$ [[lean:Demo.Half]]."
    assert any("Demo.Half" in p and "leaves out Re(s) > 1/2" in p for p in _section_problems(b, wrong))
    right = "* **Half:** For every $s$ with $\\operatorname{Re}(s) > \\tfrac{1}{2}$ and $s \\ne 1$, $f(s) \\neq 0$ [[lean:Demo.Half]]."
    assert _section_problems(b, right) == []
    # a theorem that concludes a named Prop states its conditions, unless it names it (a one-word name only quoted,
    # emphasized or tagged: "the Strip Lemma" does not name Strip)
    vague = "* **The Strip Lemma:** [[lean:Demo.strip]] Given Half-hypothesis, $f(s) \\neq 0$ for $0 < \\operatorname{Re}(s) < 1$."
    assert any("Demo.strip" in p and "Re(s) = 1/2" in p for p in _section_problems(b, vague))
    named = "* **The Strip Lemma:** [[lean:Demo.strip]] Assume **Half** [[lean:Demo.Half]]; then **Strip** holds."
    assert _section_problems(b, named) == []
    # "the same as above" inherits the conditions of the item before it
    same = ("* **Strip:** If $0 < \\operatorname{Re}(s) < 1$ and $f(s) = 0$, then $\\operatorname{Re}(s) = \\frac12$ "
            "[[lean:Demo.Strip]].\n* **Strip, restated:** The same as the statement above [[lean:Demo.Strip]].")
    assert _section_problems(b, same) == []


def test_a_theorem_formula_in_its_own_paragraph_is_part_of_its_statement():
    b = _facts_bundle()
    block = "**Lemma 7.** [[lean:Demo.strip]] Assume Half [[lean:Demo.Half]]. Then:\n\n$$\n0 < \\operatorname{Re}(s) < 1,\\ f(s) = 0 \\implies \\operatorname{Re}(s) = \\tfrac{1}{2}.\n$$"
    assert _section_problems(b, block) == []


def test_a_proof_that_defers_to_the_source_is_refused():
    note = "The proof in the source relies on the trivial character to bridge this gap."
    assert any("defers to the source" in p for p in _section_problems(bundle(), proof_note=note))


def test_tags_with_a_wrong_prefix_are_rewritten_when_the_name_resolves():
    from eddie.decompile.tags import normalize, resolver

    text, n = normalize("See [[M:Demo.main]] and [[L:main]], not [[M:Nope.thing]].", resolver(bundle()))
    assert n == 2 and text == "See [[lean:Demo.main]] and [[lean:Demo.main]], not [[M:Nope.thing]]."


def test_a_headline_under_a_stray_section_heading_is_recovered():
    body = good_text().replace("HEADLINE: Zeros sit on the line\n\n", f"## {SECTIONS[3]}\n\nZeros sit on the line.\n\n")
    doc = parse_reply(body)
    assert doc.headline == "Zeros sit on the line." and "no HEADLINE: line" not in doc.problems
    assert doc.markdown.count(f"## {SECTIONS[3]}") == 1 and "Zeros sit on the line." not in doc.markdown


def test_malformed_tags_and_the_two_classic_zero_slips_are_refused():
    b = bundle()
    assert any("[[M:riemannZeta]] is not a tag" in p for p in _section_problems(b, "Here $\\zeta$ [[M:riemannZeta]] is zeta."))
    on_line = "This gives the non-vanishing of the Riemann zeta function on the critical line."
    assert any("puts the non-vanishing on the critical line" in p for p in _section_problems(b, on_line))
    in_strip = "We show that no zeros can exist in this strip."
    assert any("no zeros in the critical strip" in p for p in _section_problems(b, in_strip))
    fine = ("There are no zeros to the right of the critical line, and the zeros in the critical strip lie on it; "
            "this is the non-vanishing in the right half of the critical strip.")
    assert _section_problems(b, fine) == []


def test_a_statement_of_named_propositions_is_stated_by_naming_them():
    b = _facts_bundle()  # Demo.strip is (h : Half) : Strip
    named = "**Lemma 8.** [[lean:Demo.strip]] Assume **Half** [[lean:Demo.Half]]. Then **Strip** holds."
    assert not any("names its result" in p for p in _section_problems(b, named))
    title_only = "**Lemma 8 (Strip from Half).** [[lean:Demo.strip]]"
    assert any("names its result" in p for p in _section_problems(b, title_only))


def test_a_statement_may_not_add_a_real_part_condition():
    b = _facts_bundle()
    odd = ("* **Half:** If $\\operatorname{Re}(s) > \\tfrac12$, $s \\ne 1$ and $f(s) = 0$, then "
           "$\\operatorname{Re}(s) = \\tfrac12$ [[lean:Demo.Half]].")
    assert any("Demo.Half" in p and "adds Re(s) = 1/2" in p for p in _section_problems(b, odd))


def test_a_headline_written_as_a_heading_is_recovered():
    plain = good_text().replace("HEADLINE: Zeros sit on the line", "## Zeros sit on the line")
    doc = parse_reply(plain)
    assert doc.headline == "Zeros sit on the line" and "no HEADLINE: line" not in doc.problems
    doc = parse_reply("## Review\n\n- fixed a tag.\n\n" + plain, refine=True)
    assert doc.headline == "Zeros sit on the line" and doc.review == "- fixed a tag."


def test_an_empty_headline_label_is_no_headline():
    for text in (good_text().replace("HEADLINE: Zeros sit on the line", "HEADLINE: "),
                 good_text().replace("HEADLINE: Zeros sit on the line", "HEADLINE:")):
        doc = parse_reply(text)
        assert doc.headline is None and "no HEADLINE: line" in doc.problems
        assert len(doc.sections) == 4  # the first section is never taken for a headline


def test_a_code_name_right_before_its_own_chip_is_dropped():
    from eddie.decompile.tags import normalize, resolver

    text, n = normalize("Assume `main` [[lean:Demo.main]], then `Demo.main` [[lean:main]]; keep `Prop` [[lean:Demo.main]].",
                        resolver(bundle()))
    assert text == "Assume [[lean:Demo.main]], then [[lean:Demo.main]]; keep `Prop` [[lean:Demo.main]]." and n == 3
