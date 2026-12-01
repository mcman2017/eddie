"""Book v4 ($0, offline): the chapters and the summary revised so that no joint of the argument is left to the
reader (four beats, the weak-link list, the joints' Lean), the checks that apply to book-v4 rows only, and the
rules that keep every earlier version, summary and bundle exactly as it was."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict

import pytest

from eddie.config import load_settings
from eddie.decompile import audit as audit_mod
from eddie.decompile import prompts, weak_links
from eddie.decompile import summary as summary_mod
from eddie.decompile import summary_audit as sa_mod
from eddie.decompile.bundle import JOINT_ROLE, MAINLINE_SLUG, Bundle, with_joints
from eddie.decompile.checks import BEAT_LABELS, V4_PROBLEM, beats_problems, chapter_beats
from eddie.decompile.phases import BOOK_PHASES, DECOMPILE_PHASES, REMARK_PHASES, uses_beats
from eddie.decompile.provider import settings_for
from eddie.decompile.store import REPLY_PROBLEMS, passes_today, shown_versions
from eddie.pipeline.orchestrator import PHASES, RunOptions, run
from eddie.pipeline.select import open_cone
from tests.test_book_v3 import VIEW, _write_test_crosswalk
from tests.test_decompile_products import (  # noqa: F401
    KATEX,
    _bundle,
    _write_test_mainline,
    built,
    opts_for,
    quiet,
    rows,
    world,
)

ALL = ("chapters", "audit", "examples", "summary")

# --- the phase is wired everywhere, and it changes nothing that came before --------------------------------------


def test_book_v4_is_a_decompiler_phase_that_reads_the_remark_and_adds_the_beats():
    assert "book-v4" in DECOMPILE_PHASES and "book-v4" in BOOK_PHASES and "book-v4" in REMARK_PHASES and "book-v4" in PHASES
    assert uses_beats("book-v4") and not uses_beats("book-v3") and not uses_beats(None)


def test_the_new_prompts_have_their_own_versions_and_the_old_ones_keep_their_fingerprints():
    assert audit_mod.fingerprint(beats=True) not in (audit_mod.fingerprint(), audit_mod.fingerprint(remark=True))
    assert audit_mod.instructions(beats=True).startswith("EDDIE-DECOMPILE-AUDIT ra3 ")
    assert audit_mod.prompt_version(remark=True) == "ra2" and audit_mod.prompt_version(remark=True, beats=True) == "ra3"
    assert sa_mod.instructions_v4(20).startswith("EDDIE-DECOMPILE-SUMMARY-AUDIT sa3 ")
    assert "Hands to" in sa_mod.instructions_v4(20) and "Hands to" not in sa_mod.instructions_v3(20)
    assert summary_mod.instructions_v4(20).startswith("EDDIE-DECOMPILE-SUMMARY su3 ")
    assert len({summary_mod.fingerprint(20), summary_mod.fingerprint(20, remark=True),
                summary_mod.fingerprint(20, remark=True, beats=True)}) == 3
    # the chapter instructions are untouched: the task rides in the input, so every earlier step key still matches
    assert "book v4" not in prompts.refine_instructions() and "book v4" not in prompts.draft_instructions()


def test_the_task_carries_the_chapters_weak_links_and_the_four_classical_proofs():
    b = _bundle()
    task = prompts.beats_task(Bundle.from_json({**b.to_json(), "chapter": 15}))
    assert task.startswith("THE TASK (book v4)") and all(f"**{x}.**" in task for x in BEAT_LABELS)
    assert "WEAK LINKS" in task and "injective adjoint" in task and prompts.EXEMPLARS_HEAD in task
    assert "Example.exists_prime_not_mem" in task  # style only: the bank's own invented names
    line = prompts.beats_task(Bundle.from_json({**b.to_json(), "slug": MAINLINE_SLUG, "chapter": 0}))
    assert "CURRENT main line" in line and "Landau's step" in line
    plain = prompts.beats_task(Bundle.from_json({**b.to_json(), "chapter": 7}))
    assert "None was recorded for this chapter" in plain


def test_the_weak_link_list_is_ours_names_only_and_every_chapter_knows_its_joints():
    assert weak_links.joints_for(0) and weak_links.joints_for(15) and weak_links.joints_for(7) == []
    assert set(weak_links.all_joints()) >= set(weak_links.joints_for(2))
    for x in weak_links.LINKS:
        assert x.gap and x.ask and all(0 <= c <= 20 for c in x.chapters)
        assert "∀" not in x.ask and ":=" not in x.ask  # words about declarations, never Lean text
    assert "(the main line, Chapter 2)" in weak_links.summary_block()
    assert len(weak_links.sha()) == 12


# --- the four beats of a chapter's Goal section -----------------------------------------------------------------

GOAL = ("The chapter supplies the junction.\n\n**Setup.** The argument starts from the smoothed sum of Chapter 3 and "
        "the ranks of Chapter 1.\n\n**Key trick:** Positivity of every scalar makes the adjoint injective, as "
        "[[lean:Demo.zero]] states.\n\n**Why it closes.** An injective adjoint lets the comparison run, so the main "
        "statement follows.\n\n**Hands on.** Chapter 2 takes the statement and uses it where the branches meet.\n\nMore.")


def test_a_goal_sections_beats_are_read_by_label_and_checked_in_order():
    found = chapter_beats(GOAL)
    assert list(found) == list(BEAT_LABELS) and found["Key trick"].startswith("Positivity") and "More." not in found["Hands on"]
    assert beats_problems(GOAL) == []
    missing = beats_problems(GOAL.replace("**Key trick:**", "Key trick:"))
    assert len(missing) == 1 and missing[0].startswith(V4_PROBLEM) and "**Key trick.**" in missing[0]
    swapped = GOAL.replace("**Setup.**", "**X.**").replace("**Hands on.**", "**Setup.**").replace("**X.**", "**Hands on.**")
    assert any("order" in p for p in beats_problems(swapped))
    assert any("says too little" in p for p in beats_problems(GOAL.replace(
        "Chapter 2 takes the statement and uses it where the branches meet.", "Chapter 2.")))
    assert beats_problems("No beats at all.")[0].startswith(V4_PROBLEM)


def test_a_version_stored_with_a_book_v4_problem_is_never_shown():
    b = _bundle()
    assert REPLY_PROBLEMS.match(f"{V4_PROBLEM}the Goal section has no **Setup.** paragraph")
    assert not passes_today("failed", [f"{V4_PROBLEM}the Goal section has no **Setup.** paragraph"], "h", "## x\n\ny", b)


# --- joints: the Lean a weak link turns on, added to the bundle ---------------------------------------------------


def test_a_bundle_without_joints_keeps_its_sha_and_joints_are_added_by_name(world):  # noqa: F811 (the fixture, from test_decompile_products)
    from eddie.decompile.bundle import build_bundle

    data, facts = world
    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        first, last = facts[0], facts[-1]
        b = build_bundle(con, first["slug"], profile="local", facts=facts)
        assert with_joints(con, b, []).sha256 == b.sha256
        outside = [r[0] for r in con.execute(
            "SELECT d.full_name FROM idx.decls d JOIN decl_metrics m ON m.decl_id = d.id WHERE m.pillar_id = ? AND "
            "d.full_name IS NOT NULL AND d.kind IN ('theorem', 'lemma') ORDER BY d.id", (last["pillar_id"],))
                   if r[0] not in b.names][:2]
        assert outside, "the synthetic tree has theorems outside the first chapter's bundle"
        have = next(iter(d.name for d in b.decls))
        got = with_joints(con, b, [have, *outside, "No.such_name"])
        added = [d for d in got.decls if d.role == JOINT_ROLE]
        assert [d.name for d in added] == outside and all(d.imported and d.chapter == last["chapter"] for d in added)
        assert [d.label for d in got.decls] == [f"L{i}" for i in range(1, len(got.decls) + 1)]
        assert any("joints added" in n for n in got.notes) and any("No.such_name" in n for n in got.notes)
        assert set(outside) <= got.names and got.sha256 != b.sha256
        assert f"({JOINT_ROLE}; Chapter {last['chapter']}" in got.render_source()
        tight = with_joints(con, b, outside, budget=10)
        assert not [d for d in tight.decls if d.role == JOINT_ROLE] and any("byte budget" in n for n in tight.notes)
    finally:
        con.close()


# --- the summary in four beats ----------------------------------------------------------------------------------


def _inputs() -> list[summary_mod.StepInput]:
    return [summary_mod.StepInput(chapter=k, slug=f"c{k}", title=f"Title {k}", act="Act I",
                                  builds_on=[(1, "Title 1")] if k > 1 else [], headline="h", goal="g", statements="s",
                                  names=[f"Demo.n{k}"], origin={"kind": "proof"}) for k in (1, 2)]


BEATS = ("Setup: the chapter starts from the ranks and the smoothed sum it is given.\n"
         "Key trick: one positive scalar per step makes the composite injective.\n"
         "Why it closes: an injective adjoint lets the comparison run, so the statement follows.\n"
         "Hands on: the next chapter takes the statement and uses it at the junction.\n")


def _v4_reply(**over: str) -> str:
    parts = {
        "overview": "Alpöge's note describes the idea. " + "word " * 240,
        "s1": "Intuition: this step fixes the chain the proof needs.\nKey formula: $$m \\le 2\\sqrt{x}$$ "
              f"[[lean:Demo.anchor]]\n{BEATS}Uses: none\nHands to: Chapter 2",
        "s2": f"Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n{BEATS}"
              "Uses: Chapter 1\nHands to: none",
        "horizon": "The cone formalizes [[lean:Demo.anchor]]. " + "word " * 80,
        "outlook": "The final theorem states the result. " + "word " * 80,
    }
    parts.update(over)
    return (f"TITLE: T\n\n## How the proof works\n\n{parts['overview']}\n\n## Step 1 · Chapter 1: x\n\n{parts['s1']}\n\n"
            f"## Step 2 · Chapter 2: y\n\n{parts['s2']}\n\n## What the archive formalizes along the way\n\n"
            f"{parts['horizon']}\n\n## Where the reduction leads\n\n{parts['outlook']}")


def _check(text: str) -> summary_mod.SummaryDoc:
    return summary_mod.check_summary(summary_mod.parse_summary(text, v4=True), _inputs(), katex=None,
                                     require_katex=False, remark=VIEW)


def test_a_book_v4_summary_passes_with_four_beats_and_reads_back_the_same():
    doc = _check(_v4_reply())
    assert doc.problems == [], doc.problems
    one, two = doc.steps
    assert (one["hands"], one["uses"], two["hands"], two["uses"]) == ([2], [], [], [1])
    assert one["trick_md"].startswith("one positive scalar") and one["key_ref"] == "Demo.anchor"
    # text_md holds the whole step, so a reader that knows nothing of beats (an older page, the checks) loses nothing
    assert one["text_md"] == summary_mod.beats_text(one) and one["text_md"].startswith("**Setup.** the chapter starts")
    again = summary_mod.parse_summary("TITLE: T\n\n" + doc.markdown, v4=True)
    assert again.steps == [{**s, "title": t} for s, t in zip(doc.steps, ("Title 1", "Title 2"), strict=True)]
    row = {"title": "T", "arc_md": doc.arc_md, "steps": json.dumps(doc.steps), "outlook_md": doc.outlook_md,
           "horizon_md": doc.horizon_md, "prompt_version": None, "version": 9}
    assert summary_mod.is_v4(row) and summary_mod.is_v3(row)  # recognised by its steps where a copy dropped the version
    assert "Setup: the chapter starts" in summary_mod.as_markdown(row) and "Hands to: Chapter 2" in summary_mod.as_markdown(row)
    assert not summary_mod.is_v4({"steps": json.dumps([{"step": 1, "text_md": "x"}]), "prompt_version": "su2"})


@pytest.mark.parametrize(("over", "problem"), [
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n"
            + BEATS.replace("Key trick:", "Trick:") + "Uses: Chapter 1\nHands to: none"}, "step 2 has no 'Key trick:' line"),
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n"
            + BEATS + "Uses: Chapter 1"}, "step 2 has no 'Hands to:' line"),
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n"
            + BEATS + "Uses: Chapter 1\nHands to: Chapter 1"}, "hands to chapter 1, which does not build on chapter 2"),
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$\\mathrm{HStatement}\\,n\\,M$$ [[lean:Demo.n2]]\n"
            + BEATS + "Uses: Chapter 1\nHands to: none"}, "key formula has no relation"),
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n"
            + BEATS.replace("one positive scalar per step makes the composite injective.", "positivity.")
            + "Uses: Chapter 1\nHands to: none"}, "'Key trick' has 1 words"),
    ({"s1": "Intuition: this step fixes the chain the proof needs.\nKey formula: $$m \\le 2\\sqrt{x}$$ "
            f"[[lean:Demo.anchor]]\n{BEATS}Uses: Chapter 2\nHands to: Chapter 2"}, "uses chapter 2"),
])
def test_the_book_v4_summary_checks_catch_each_slip(over, problem):
    got = _check(_v4_reply(**over)).problems
    assert any(problem in p for p in got), got


def test_a_named_statement_may_stand_as_a_key_formula_when_the_setup_says_so():
    named = BEATS.replace("the chapter starts from the ranks and the smoothed sum it is given.",
                          "the Lean packages the result as a named statement, whose content the material does not unfold.")
    doc = _check(_v4_reply(s2="Intuition: the junction of the two branches.\nKey formula: $$\\mathrm{HStatement}\\,n\\,M$$ "
                              f"[[lean:Demo.n2]]\n{named}Uses: Chapter 1\nHands to: none"))
    assert doc.problems == [], doc.problems


def test_an_input_without_beats_hashes_as_it_always_did_and_the_weak_list_starts_a_fresh_summary():
    inputs = _inputs()
    old = hashlib.sha256(json.dumps([{k: v for k, v in asdict(i).items() if k != "beats"} for i in inputs],
                                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    assert summary_mod.inputs_sha(inputs) == old
    inputs[0].beats = "Setup: x"
    assert summary_mod.inputs_sha(inputs) != old
    assert summary_mod.inputs_sha(_inputs(), None, None, "w1") != summary_mod.inputs_sha(_inputs(), None, None, "w2") != old
    text = summary_mod.summary_input(inputs, None, VIEW, beats=True)
    assert "HANDS TO (the chapters that build on this one): Chapter 2 (Title 2)" in text
    assert "ITS FOUR BEATS (from the chapter):\nSetup: x" in text and "WEAK LINKS" in text
    assert "HANDS TO" not in summary_mod.summary_input(inputs, None, VIEW) and summary_mod.feeds(inputs) == {
        1: [(2, "Title 2")], 2: []}


def test_a_chapter_also_builds_on_what_the_main_line_shows_it_taking():
    line = {"nodes": [{"id": 1, "chapter": 2}, {"id": 2, "chapter": 15}, {"id": 3, "chapter": 2}, {"id": 4, "chapter": 20}],
            "edges": [{"source": 1, "target": 2}, {"source": 3, "target": 1}, {"source": 4, "target": 3}]}
    assert summary_mod.line_uses(line) == {2: [15], 20: [2]} and summary_mod.line_uses(None) == {}
    facts = [{"chapter": c, "slug": f"c{c}", "title": f"T{c}", "tier": "x", "builds_on": [{"chapter": 2, "title": "T2"}]
              if c == 15 else [], "final_theorems": [], "bottlenecks": []} for c in (2, 15, 20)]
    plain = summary_mod.gather(facts, {}, {})
    assert [i.builds_on for i in plain] == [[], [(2, "T2")], []]  # as the cone lists them
    lined = summary_mod.gather(facts, {}, {}, line=line)
    assert [i.builds_on for i in lined] == [[(15, "T15")], [(2, "T2")], [(2, "T2")]]
    assert summary_mod.feeds(lined) == {2: [(15, "T15"), (20, "T20")], 15: [(2, "T2")], 20: []}


def test_the_summary_audit_reads_a_book_v4_summary_like_a_book_v3_one():
    notes = ("VERDICT: needs_fix\n\n## Notes\n- Overview faithful: the route follows the main line.\n- Step 1 needs_fix: the "
             "key trick is not one the chapter states.\n- Horizon faithful: read.\n- Outlook faithful: read.")
    doc = sa_mod.check(sa_mod.parse(notes), 1, v3=True)
    assert not doc.problems and sa_mod.fix_problems(doc.items) == [
        "R3 audit (needs_fix): step 1: the key trick is not one the chapter states."]
    assert sa_mod.prompt_version(v3=True, v4=True) == "sa3" and sa_mod.prompt_version(v3=True) == "sa2"


# --- a whole book-v4 run on the mock -----------------------------------------------------------------------------


def _v4(db, *products: str, passes: int = 1) -> RunOptions:
    return RunOptions(phase="book-v4", concurrency=1, db=db, provider="mock", katex=KATEX, passes=passes, r3_fix=1,
                      r3_effort="xhigh", products=products)


def _shown(db) -> dict[str, dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return shown_versions(con)
    finally:
        con.close()


def test_book_v4_revises_the_book_in_four_beats_and_writes_the_new_summary(world, tmp_path, monkeypatch):  # noqa: F811 (the fixture, from test_decompile_products)
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app
    from eddie.planner.summary_links import page_links

    data, facts = world
    _write_test_mainline(data)
    _write_test_crosswalk(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet).stopped is None
    before = {slug: r["id"] for slug, r in _shown(db).items()}
    done = run(settings, _v4(db, "mainline", "chapters", "audit", "examples"), log=quiet)
    assert done.stopped is None, done
    keys = [k for (k,) in rows(db, "SELECT step_key FROM proof_chapters")]
    assert len([k for k in keys if re.search(r":y[0-9a-f]{8}:p1:", k)]) == len(facts) + 1  # every chapter and the line
    assert not [k for k in keys if re.search(r":x[0-9a-f]{8}:p", k)]  # no book-v3 step was written by this phase
    shown = _shown(db)
    assert set(shown) == set(before) | {MAINLINE_SLUG} and all(shown[s]["id"] != i for s, i in before.items())
    for row in shown.values():  # each shown version is a book-v4 revision, with the four beats in its Goal
        assert json.loads(row["stats"])["v4"] and list(chapter_beats(row["proof_md"])) == list(BEAT_LABELS)
    audits = rows(db, "SELECT prompt_version, verdict FROM proof_audits WHERE prompt_version = 'ra3'")
    assert len(audits) == len(facts) + 1 and {v for _p, v in audits} == {"faithful"}
    assert rows(db, "SELECT DISTINCT phase FROM pipeline_steps WHERE step_key LIKE 'dc:%:y%'") == [("book-v4",)]
    summ = _v4(db, "summary", "summary-audit")
    assert run(settings, summ, log=quiet).stopped is None
    (pv, horizon, steps) = rows(db, "SELECT prompt_version, horizon_md, steps FROM proof_summaries "
                                    "ORDER BY version DESC LIMIT 1")[0]
    steps = json.loads(steps)
    assert pv == "su3" and horizon and len(steps) == len(facts)
    assert all(s["setup_md"] and s["trick_md"] and s["closes_md"] and s["hands_md"] and "hands" in s for s in steps)
    assert rows(db, "SELECT verdict, prompt_version FROM summary_audits ORDER BY id DESC LIMIT 1") == [("faithful", "sa3")]
    monkeypatch.setenv("EDDIE_PROOF_DB", str(db))
    got = TestClient(create_app()).get("/api/summary").json()
    assert got["format"] == "v3" and got["beats"] is True and got["provenance"]["stale"] is False
    assert all(s["setup_md"] and s["hands_md"] and s["text_md"].startswith("**Setup.**") for s in got["steps"])
    by_chapter = {s["chapter"]: s for s in got["steps"]}
    from eddie.planner.mainline import load_mainline

    line = load_mainline(data / "index" / "landscape" / "mainline.json")
    builds = {i.chapter: {c for c, _t in i.builds_on} for i in summary_mod.gather(facts, {}, {}, line=line)}
    assert any(s["hands"] for s in got["steps"])
    for s in got["steps"]:  # "Hands to" names only chapters that build on the step's chapter
        assert all(s["chapter"] in builds[h["chapter"]] and h["slug"] == by_chapter[h["chapter"]]["slug"] for h in s["hands"])
    assert page_links(got)  # the page's link inventory reads the beats too
    assert run(settings, _v4(db, "mainline", "chapters", "audit", "examples"), log=quiet).calls == 0
    assert run(settings, summ, log=quiet).calls == 0  # nothing is sent twice


def test_a_book_v4_revision_without_the_beats_is_stored_failed_and_the_old_version_stays_shown(world, tmp_path, monkeypatch):  # noqa: F811 (the fixture, from test_decompile_products)
    data, facts = world
    _write_test_mainline(data)
    _write_test_crosswalk(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet).stopped is None
    before = _shown(db)
    monkeypatch.setitem(weak_links.JARGON, 1, ("[mock:no-beats]",))  # the mock leaves the beats out of chapter 1
    assert run(settings, _v4(db, "chapters", "audit"), log=quiet).stopped is None
    after = _shown(db)
    one = facts[0]["slug"]
    assert after[one]["id"] == before[one]["id"]  # the book-v4 revision failed its own check: nothing changes for readers
    failed = rows(db, "SELECT status, problems FROM proof_chapters WHERE pillar_slug = ? ORDER BY version DESC LIMIT 1", one)
    assert failed[0][0] == "failed" and json.loads(failed[0][1])[0].startswith(V4_PROBLEM)
    assert all(after[f["slug"]]["id"] != before[f["slug"]]["id"] for f in facts[1:])
    # the old version of chapter 1 was not audited again: book v4 reviews only its own revisions
    assert len(rows(db, "SELECT 1 FROM proof_audits WHERE prompt_version = 'ra3'")) == len(facts) - 1


def test_the_book_v4_forecast_prices_the_revisions_with_their_joints_and_task(world, tmp_path):  # noqa: F811 (the fixture, from test_decompile_products)
    from eddie.decompile.estimate import forecast_products

    data, facts = world
    _write_test_mainline(data)
    _write_test_crosswalk(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet).stopped is None

    def calls(*products: str) -> dict[str, tuple[int, int]]:
        fc = forecast_products(settings, provider="mock", chapters=None, passes=1, products=products, r3_fix=1,
                               db=db, cap_nano=10**12, phase="book-v4", r3_effort="xhigh")
        return {r.product: (r.calls, r.reusable) for r in fc.rows}

    first = calls("mainline", "chapters", "audit", "summary", "summary-audit")
    assert first["chapters"] == (len(facts), 0) and first["main line"][0] == 1 and first["summary"][0] >= 1
    assert run(settings, _v4(db, "mainline", "chapters"), log=quiet).stopped is None
    assert calls("chapters")["chapters"] == (0, len(facts))  # the same step keys as the run wrote
    assert calls("audit")["audit"] == (len(facts), 0)  # each book-v4 revision waits for its audit


# --- what the second pass taught: a check that reads numbered references, and repair hints ----------------------


def _two_decl_bundle() -> Bundle:
    from eddie.decompile.bundle import SourceDecl

    def decl(i: int, name: str, text: str) -> SourceDecl:
        return SourceDecl(label=f"L{i}", id=i, name=name, kind="theorem", module="M", path="M.lean", lines=(i, i), chapter=3,
                          chapter_title="T", role="main", imported=False, text=text, truncated=False, context=None)

    return Bundle(slug="t", chapter=3, chapters=20, title="T", tier_label="Foundations", act="Act I", profile="local",
                  budget_bytes=1000, mathlib=[], mathlib_rev=None, mathlib_missing=[], builds_on=[], feeds=[], key_order=[],
                  decls=[decl(1, "Demo.reflect", "theorem Demo.reflect (ψ : DirichletCharacter ℂ M) (hψ : ψ.IsPrimitive) "
                                                 "(h : LFunction ψ s = 0) : LFunction ψ⁻¹ (1 - s) = 0 := by\n  exact demo"),
                         decl(2, "Demo.final", "theorem Demo.final : RiemannHypothesis := by\n  exact demo")])


def _chapter(lemmas: str) -> str:
    from eddie.decompile.parse import SECTIONS

    filler = "word " * 160
    return (f"HEADLINE: a demo chapter\n\n## {SECTIONS[0]}\n\n{filler} In symbols, $x = 1$.\n\n## {SECTIONS[1]}\n\n{filler}\n\n"
            f"## {SECTIONS[2]}\n\n{lemmas}\n\n## {SECTIONS[3]}\n\n**Theorem 2.** [[lean:Demo.final]] The Riemann hypothesis "
            f"holds, as the Mathlib proposition states it.\n\n**Proof.**\n\n1. {filler}\n\n∎")


def test_a_statement_cited_by_its_number_counts_for_a_hypothesis_word():
    from eddie.decompile.checks import check_doc
    from eddie.decompile.parse import parse_reply

    stated = ("**Theorem 1.** [[lean:Demo.reflect]] Let $\\psi$ be a primitive character modulo $M$ with $L(s,\\psi) = 0$. "
              "Then $L(1-s,\\psi^{-1}) = 0$.")
    by_number = "By Theorem 1, whose character is primitive, the zero reflects, and the final file applies [[lean:Demo.final]]."
    by_nothing = "For a primitive character the zero reflects, and the final file applies [[lean:Demo.final]]."

    def problems(paragraph: str) -> list[str]:
        doc = parse_reply(_chapter(f"{stated}\n\n{paragraph}"))
        return [p for p in check_doc(doc, _two_decl_bundle(), katex=None, require_katex=False).problems if "primitive" in p]

    assert problems(by_number) == []  # Theorem 1's declaration has the hypothesis, and the paragraph cites Theorem 1
    assert len(problems(by_nothing)) == 1  # the slip the check is for: a hypothesis no cited declaration has
    assert len(problems(by_nothing.replace("the final file", "by Theorem 7, the final file"))) == 1  # no such statement


def test_the_second_reader_is_told_how_to_repair_the_problems_it_tends_to_leave():
    b = _bundle()
    problems = ["the statement of Demo.zero in '**Theorem 8 (two results)…' adds Re(s) ≥ 1, which neither its Lean statement "
                "nor anything it cites has", "2914 words: a chapter needs 450 to 2,600"]
    text = prompts.refine_input(b, headline="h", markdown="## x\n\ny", problems=problems, warnings=[], version=3)
    assert "HOW TO REPAIR THEM" in text and "separate **Proof.** paragraph" in text and "Never cut a hypothesis" in text
    assert len(prompts.repair_hints(problems)) == 2 and prompts.repair_hints(["KaTeX cannot render 'x': bad"]) == []
    plain = prompts.refine_input(b, headline="h", markdown="## x\n\ny", problems=["no formulas"], warnings=[], version=3)
    assert "HOW TO REPAIR THEM" not in plain
    assert "HOW TO REPAIR" not in prompts.refine_instructions()  # the instructions, and so every step key, are unchanged


def test_a_book_v4_summary_may_tag_what_the_main_lines_goal_tags():
    row = {"headline": "h", "version": 8, "source": "ember", "bundle_sha256": "b",
           "proof_md": "## Mathematical goal and intuition\n\nThe junction [[lean:Demo.junction]] joins [[lean:Demo.n1]].\n\n"
                       "## Key definitions and objects\n\n[[lean:Demo.deep]] is defined."}
    plain = summary_mod.mainline_input(row, {"1": "role"})
    assert "names" not in plain  # an earlier summary's inputs hash as they always did
    line = summary_mod.mainline_input(row, {"1": "role"}, names=True)
    assert line["names"] == ["Demo.junction", "Demo.n1"] and "`Demo.junction`" in line["goal"]  # the goal's tags only
    reply = _v4_reply(overview="Alpöge's note describes the idea. The junction [[lean:Demo.junction]] closes it. " + "word " * 240)
    doc = summary_mod.parse_summary(reply, v4=True)
    refused = summary_mod.check_summary(summary_mod.parse_summary(reply, v4=True), _inputs(), katex=None,
                                        require_katex=False, remark=VIEW).problems
    assert refused == ["[[lean:Demo.junction]] is not one of the names given"]
    assert summary_mod.check_summary(doc, _inputs(), katex=None, require_katex=False, remark=VIEW, mainline=line).problems == []
    assert "Demo.junction" in summary_mod.summary_input(_inputs(), line, VIEW, beats=True).split("NAMES YOU MAY TAG: ")[1].split("\n")[0]
    assert summary_mod.inputs_sha(_inputs(), line) != summary_mod.inputs_sha(_inputs(), plain)
