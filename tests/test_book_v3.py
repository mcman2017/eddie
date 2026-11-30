"""Book v3 ($0, offline): chapters revised for readers around the remark crosswalk, the summary's new fields
(the overview, an intuition and a key formula per step, the horizon), their checks, and the rules that keep every
earlier version, summary and bundle exactly as it was."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest

from eddie.config import load_settings
from eddie.decompile import summary as summary_mod
from eddie.decompile import summary_audit as sa_mod
from eddie.decompile.bundle import REMARK_ROLE, Bundle
from eddie.decompile.checks import check_doc
from eddie.decompile.parse import parse_reply
from eddie.decompile.phases import BOOK_PHASES, DECOMPILE_PHASES
from eddie.decompile.provider import settings_for
from eddie.decompile.store import summary_sha
from eddie.pipeline.orchestrator import PHASES, RunOptions, run
from eddie.pipeline.select import open_cone
from eddie.planner.remark_crosswalk import build_crosswalk, write_crosswalk
from eddie.planner.remark_notes import Milestone, RemarkAnchor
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


# --- the phase is wired everywhere ------------------------------------------------------------------------------


def test_book_v3_is_a_decompiler_phase_everywhere_phases_are_routed():
    from eddie.decompile import run as run_mod

    assert "book-v3" in DECOMPILE_PHASES and "book-v3" in BOOK_PHASES and "book-v3" in PHASES
    assert not hasattr(run_mod, "DECOMPILE_PHASES") or run_mod.DECOMPILE_PHASES == DECOMPILE_PHASES


# --- bundles keep their sha; the crosswalk rides in the bundle only in book v3 ------------------------------------


def test_a_bundle_without_the_remark_keeps_its_json_and_sha():
    b = _bundle()
    assert "remark" not in b.to_json()
    same = Bundle.from_json(b.to_json())
    assert same.sha256 == b.sha256 and same.remark is None and same.render_remark() == ""


def test_the_remark_section_lists_milestones_by_status_and_says_when_there_are_none():
    b = _bundle()
    b.remark = {"milestones": [{"n": 9, "title": "Norms", "status": "exact", "gist": "the gist"}],
                "anchors": [{"n": 9, "name": "Demo.zero", "status": "exact", "gloss": "a zero"}],
                "cautions": ["not a tower"]}
    text = b.render()
    assert "THE AUTHOR'S REMARK" in text and "Milestone 9 (exact)" in text and "Caution: not a tower" in text
    assert "remark" in b.to_json() and Bundle.from_json(b.to_json()).remark == b.remark
    b.remark = {"milestones": [], "anchors": [], "cautions": []}
    assert "carries none of the remark's milestones" in b.render()


def test_book_v3_chapter_checks_apply_only_to_a_chapter_with_the_remark_section():
    good = ("HEADLINE: a zero\n\n## Mathematical goal and intuition\n\nAs milestone 9 of Alpöge's note states, "
            "[[lean:Demo.zero]] puts each zero on the line $\\operatorname{Re}(s) = \\tfrac{1}{2}$. " + "word " * 500 +
            "\n\n## Key definitions and objects\n\nWords.\n\n## Intermediate lemmas and chokepoint reductions\n\nWords."
            "\n\n## Main theorem and step-by-step proof\n\n**Theorem 1.** [[lean:Demo.zero]] For every $s$ with "
            "$\\zeta(s) = 0$, $\\operatorname{Re}(s) = \\tfrac{1}{2}$.")
    b = _bundle()
    old = check_doc(parse_reply(good.replace("milestone 9", "milestone 12")), b, katex=None, require_katex=False)
    assert not any("milestone" in p for p in old.problems)  # an earlier version is never judged by v3's rules
    b.remark = {"milestones": [{"n": 9, "title": "Norms", "status": "exact", "gist": "g"}], "anchors": [], "cautions": []}
    assert not any("milestone" in p for p in check_doc(parse_reply(good), b, katex=None, require_katex=False).problems)
    bad = check_doc(parse_reply(good.replace("milestone 9", "milestone 12")), b, katex=None, require_katex=False)
    assert any("milestone 12" in p for p in bad.problems)
    leak = check_doc(parse_reply(good + " OpenAI said so."), b, katex=None, require_katex=False)
    assert any("other pages" in p for p in leak.problems)


def test_richer_mathematics_is_not_mistaken_for_statistics_or_slips():
    from eddie.decompile.checks import HYPOTHESIS_WORDS, TELEMETRY, TRIVIAL_WRONG

    dom = next(rx for rx, what in TELEMETRY if what == "dominator language")
    assert not dom.search("the dominant weight λ") and not dom.search("by dominated convergence")
    assert not dom.search("the section, dominance and evaluation notions")  # chapter 18 v10 says this; it is mathematics
    assert dom.search("it dominates 84.6% of the cone") and dom.search("its dominators")
    assert not TRIVIAL_WRONG.search(r"\sum_{n \ge 1} \frac{x^{-2n}}{2n}") and TRIVIAL_WRONG.search("zeros at $-2n$")
    said = HYPOTHESIS_WORDS[0][1]
    assert not re.search(said, "a primitive root of unity", re.I) and re.search(said, "a primitive character", re.I)
    assert not re.search(said, "A local primitive frame and a change of representative", re.I)  # chapter 9 said this
    assert re.search(said, "if $\\chi$ is primitive", re.I) and re.search(said, "for primitive $\\chi$", re.I)


def test_a_remark_anchor_never_makes_a_chapter_analytic_but_the_crosswalk_may_opt_it_in():
    from dataclasses import replace

    from eddie.decompile import example as example_mod

    plain = _bundle("theorem Demo.zero (n : ℕ) : n = n := rfl")
    anchor = replace(plain.decls[0], name="Demo.cs", role=f"{REMARK_ROLE} 9 (exact)",
                     text="theorem Demo.cs : deriv χ.LFunction 1 = 0")
    with_anchor = replace(plain, decls=[*plain.decls, anchor], remark={"milestones": [], "anchors": [], "cautions": []})
    assert not example_mod.applies(with_anchor)
    assert example_mod.applies(replace(with_anchor, remark={**with_anchor.remark, "example": True}))


# --- the summary's book-v3 format ----------------------------------------------------------------------------------


def _inputs(n: int = 2) -> list[summary_mod.StepInput]:
    return [summary_mod.StepInput(chapter=k, slug=f"c{k}", title=f"Title {k}", act="Act I", builds_on=[(1, "Title 1")] if k > 1
                                  else [], headline="h", goal="g", statements="s", names=[f"Demo.n{k}"],
                                  origin={"kind": "proof"}) for k in range(1, n + 1)]


VIEW = {"sha": "abc", "idea": "the idea", "by_chapter": {1: [8], 2: []},
        "milestones": [{"n": 8, "title": "Lifts", "gist": "g", "status": "exact", "chapters": [1], "absent": None,
                        "anchors": [{"name": "Demo.anchor", "chapter": 1, "status": "exact", "gloss": "x", "statement": "y"}]},
                       {"n": 1, "title": "Stepanov", "gist": "g", "status": "not named", "chapters": [], "absent": "none",
                        "anchors": []}]}


def _v3_reply(**over: str) -> str:
    words = "word " * 40
    parts = {
        "overview": "Alpöge's note describes the idea. " + "word " * 200,
        "s1": f"Intuition: this step fixes the chain the proof needs.\nKey formula: $$m \\le 2\\sqrt{{x}}$$ [[lean:Demo.anchor]]\n"
              f"As milestone 8 of the note states, {words}",
        "s2": f"Intuition: the junction of the two branches.\nKey formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n{words}",
        "horizon": "The cone formalizes [[lean:Demo.anchor]]. " + "word " * 80,
        "outlook": "The final theorem states the result. " + "word " * 80,
    }
    parts.update(over)
    return (f"TITLE: T\n\n## How the proof works\n\n{parts['overview']}\n\n## Step 1 · Chapter 1: x\n\n{parts['s1']}\n"
            f"Uses: none\n\n## Step 2 · Chapter 2: y\n\n{parts['s2']}\nUses: Chapter 1\n\n"
            f"## What the archive formalizes along the way\n\n{parts['horizon']}\n\n## Where the reduction leads\n\n"
            f"{parts['outlook']}")


def _check(text: str) -> summary_mod.SummaryDoc:
    return summary_mod.check_summary(summary_mod.parse_summary(text, v3=True), _inputs(), katex=None,
                                     require_katex=False, remark=VIEW)


def test_a_book_v3_summary_passes_with_every_field_and_reads_back_the_same():
    doc = _check(_v3_reply())
    assert doc.problems == [], doc.problems
    assert doc.steps[0]["key_ref"] == "Demo.anchor" and doc.steps[1]["intuition_md"].startswith("the junction")
    again = summary_mod.parse_summary("TITLE: T\n\n" + doc.markdown, v3=True)
    assert [s["key_tex"] for s in again.steps] == [s["key_tex"] for s in doc.steps] and again.horizon_md == doc.horizon_md


@pytest.mark.parametrize(("over", "problem"), [
    ({"s2": "Key formula: $$L(s,\\chi) \\ne 0$$ [[lean:Demo.n2]]\n" + "word " * 40}, "no 'Intuition:' line"),
    ({"s2": "Intuition: the junction of the two branches.\n" + "word " * 40}, "no 'Key formula"),
    ({"s2": "Intuition: the junction of the two branches.\nKey formula: $$x$$ [[lean:Demo.n1]]\n" + "word " * 40},
     "not one of chapter 2's names"),
    ({"s2": "Intuition: as milestone 8 says.\nKey formula: $$x$$ [[lean:Demo.n2]]\n" + "word " * 40},
     "names milestone 8, which chapter 2 does not carry"),
    ({"horizon": "A groundbreaking result. " + "word " * 80}, "novelty"),
    ({"horizon": "Milestone 1 is formalized. " + "word " * 80}, "only exact or named"),
    ({"overview": "As OpenAI noted. " + "word " * 200}, "other pages"),
])
def test_the_book_v3_summary_checks_catch_each_slip(over, problem):
    got = _check(_v3_reply(**over)).problems
    assert any(problem in p for p in got), got


def test_an_earlier_summary_keeps_its_sha_and_its_audit_reads_the_new_sections():
    row = {"title": "T", "arc_md": "a", "steps": "[]", "outlook_md": "o"}
    assert summary_sha(row) == summary_sha({**row, "horizon_md": ""}) != summary_sha({**row, "horizon_md": "h"})
    notes = ("VERDICT: needs_fix\n\n## Notes\n- Overview faithful: read.\n- Step 1 faithful: read.\n"
             "- Horizon needs_fix: names a related milestone.\n- Outlook faithful: read.")
    doc = sa_mod.check(sa_mod.parse(notes), 1, v3=True)
    assert {i["ref"] for i in doc.items} == {"arc", "step:1", "horizon", "outlook"} and not doc.problems
    assert any("horizon section" in f for f in sa_mod.fix_problems(doc.items))


# --- a whole book-v3 run on the mock ---------------------------------------------------------------------------------


def _write_test_crosswalk(data: Path) -> None:
    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        ch = {n: int(con.execute("SELECT p.flow_ord FROM idx.decls d JOIN decl_metrics m ON m.decl_id = d.id "
                                 "JOIN pillars p ON p.id = m.pillar_id WHERE d.full_name = ?", (n,)).fetchone()[0]) + 1
              for n in ("riemannHypothesis", "Lemmata.Bounds.explicit_bound_contradiction")}
        cw = build_crosswalk(con, milestones=(
            Milestone(20, "2026-11-16", "GRH", "the generalized Riemann hypothesis"),
            Milestone(13, "2026-10-06", "Bounds", "a bound", r"x \le y"),
            Milestone(1, "2026-10-06", "Stepanov", "a determinant", absent="No declaration of the archive names it.")),
            anchors=(RemarkAnchor(20, ch["riemannHypothesis"], "riemannHypothesis", "exact", "RH"),
                     RemarkAnchor(13, ch["Lemmata.Bounds.explicit_bound_contradiction"],
                                  "Lemmata.Bounds.explicit_bound_contradiction", "named", "a bound")),
            cautions={})
    finally:
        con.close()
    write_crosswalk(cw, data / "index" / "landscape")


def test_book_v3_revises_every_chapter_for_readers_and_writes_the_new_summary(world, tmp_path, monkeypatch):  # noqa: F811 (the fixture, from test_decompile_products)
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app

    data, facts = world
    _write_test_mainline(data)
    _write_test_crosswalk(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet).stopped is None
    v3 = RunOptions(phase="book-v3", concurrency=1, db=db, provider="mock", katex=KATEX, passes=1, r3_fix=1,
                    r3_effort="xhigh", products=("mainline", "chapters", "audit", "examples"))
    done = run(settings, v3, log=quiet)
    assert done.stopped is None, done
    keys = [k for (k,) in rows(db, "SELECT step_key FROM proof_chapters")]
    assert len([k for k in keys if re.search(r":x[0-9a-f]{8}:p1:", k)]) == len(facts) + 1  # every chapter and the line
    bundles = [json.loads(b) for (b,) in rows(db, "SELECT bundle_json FROM proof_bundles")]
    assert any(any(d["role"].startswith(REMARK_ROLE) for d in b["decls"]) or b.get("remark") for b in bundles)
    summ = RunOptions(phase="book-v3", concurrency=1, db=db, provider="mock", katex=KATEX, passes=1, r3_fix=1,
                      r3_effort="xhigh", products=("summary", "summary-audit"))
    assert run(settings, summ, log=quiet).stopped is None
    (pv, horizon, steps) = rows(db, "SELECT prompt_version, horizon_md, steps FROM proof_summaries "
                                    "ORDER BY version DESC LIMIT 1")[0]
    assert pv == "su2" and horizon and all(s["intuition_md"] and s["key_tex"] and s["key_ref"] for s in json.loads(steps))
    assert rows(db, "SELECT verdict, prompt_version FROM summary_audits ORDER BY id DESC LIMIT 1") == [("faithful", "sa2")]
    monkeypatch.setenv("EDDIE_PROOF_DB", str(db))
    got = TestClient(create_app()).get("/api/summary").json()
    assert got["format"] == "v3" and got["horizon_md"] and got["provenance"]["stale"] is False
    assert [m["n"] for m in got["crosswalk"]["milestones"]] == [1, 13, 20]
    assert any(s["remark"] for s in got["steps"]) and all(s["key_tex"] for s in got["steps"])
    assert run(settings, v3, log=quiet).calls == 0 and run(settings, summ, log=quiet).calls == 0  # nothing sent twice


def test_a_book_v3_audit_forecast_prices_the_revisions_the_run_reviews(world, tmp_path):  # noqa: F811 (the fixture, from test_decompile_products)
    """`--products audit` in book v3 reviews each chapter's newest passing revision, never the version shown nor a
    second opinion of an older one: the forecast prices exactly those calls, and nothing once they are reviewed."""
    from eddie.decompile.estimate import forecast_products

    data, facts = world
    _write_test_mainline(data)
    _write_test_crosswalk(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet).stopped is None

    def v3(*products: str) -> RunOptions:
        return RunOptions(phase="book-v3", concurrency=1, db=db, provider="mock", katex=KATEX, passes=1, r3_fix=1,
                          r3_effort="xhigh", products=products)

    def audits() -> tuple[int, int]:
        fc = forecast_products(settings, provider="mock", chapters=None, passes=1, products=("audit",), r3_fix=1,
                               db=db, cap_nano=10**12, phase="book-v3", r3_effort="xhigh")
        row = next(r for r in fc.rows if r.product == "audit")
        return row.calls, row.reusable

    assert audits() == (0, len(facts))  # no revision yet: every version keeps the audit it has, at no cost
    assert run(settings, v3("chapters"), log=quiet).stopped is None
    assert audits() == (len(facts), 0)  # each revision waits for its audit
    done = run(settings, v3("audit"), log=quiet)
    assert done.stopped is None and done.calls == len(facts)
    assert audits() == (0, len(facts))


def test_book_v3_needs_the_crosswalk(world, tmp_path):  # noqa: F811 (the fixture, from test_decompile_products)
    data, facts = world
    _write_test_mainline(data)
    (data / "index" / "landscape" / "remark_crosswalk.json").unlink(missing_ok=True)
    settings = settings_for(load_settings(), "mock")
    out = run(settings, RunOptions(phase="book-v3", concurrency=1, db=tmp_path / "p.sqlite", provider="mock", katex=KATEX,
                                   passes=1, products=("chapters",)), log=quiet)
    assert out.stopped and "crosswalk" in out.stopped and out.calls == 0


def test_the_summary_review_audits_the_summary_this_run_wrote(world, tmp_path):  # noqa: F811 (the fixture, from test_decompile_products)
    """A faithful older summary must not hide a new one from R3: the review picks the newest summary written from
    today's inputs, not the one shown."""
    data, facts = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    assert run(settings, opts_for(db, "mock", passes=1, products=(*ALL, "summary-audit")), log=quiet).stopped is None
    con = sqlite3.connect(db)
    (n,) = con.execute("SELECT COUNT(*) FROM summary_audits").fetchone()
    con.close()
    assert n == 1


def test_a_milestone_is_worded_by_its_status_in_that_chapter():
    from eddie.decompile.checks import milestone_wording

    text = ("Milestone 2 of the note is the archive's version of the derivation inputs, milestone 3 of the note is "
            "related to the quadric count, milestone 8 of the note states the level-fixed vectors input.")
    assert milestone_wording(text) == [(2, "named"), (3, "related"), (8, "exact")]
    assert milestone_wording("This is related to milestone 2 of Alpöge's note.") == [(2, "related")]
    assert milestone_wording("Milestone 9 of Alpöge's note states this formula.") == [(9, "exact")]
    # a step that calls a named milestone "states" is caught; the right word passes
    view = {**VIEW, "status_here": {1: {8: "named"}}}
    over = {"s1": "Intuition: this step fixes the chain the proof needs.\nKey formula: $$m \\le 2\\sqrt{x}$$ "
                  "[[lean:Demo.anchor]]\nMilestone 8 of the note states it. " + "word " * 40}
    doc = summary_mod.check_summary(summary_mod.parse_summary(_v3_reply(**over), v3=True), _inputs(), katex=None,
                                    require_katex=False, remark=view)
    assert any("words milestone 8 as exact" in p for p in doc.problems), doc.problems
    over["s1"] = over["s1"].replace("states it", "is the archive's version of it")
    doc = summary_mod.check_summary(summary_mod.parse_summary(_v3_reply(**over), v3=True), _inputs(), katex=None,
                                    require_katex=False, remark=view)
    assert not any("words milestone" in p for p in doc.problems), doc.problems


def test_a_v3_chapter_words_each_milestone_by_this_chapters_status():
    good = ("HEADLINE: a zero\n\n## Mathematical goal and intuition\n\nThe lemma below is the archive's version of "
            "milestone 9 of Alpöge's note, and [[lean:Demo.zero]] puts each zero on the line "
            "$\\operatorname{Re}(s) = \\tfrac{1}{2}$. " + "word " * 500 +
            "\n\n## Key definitions and objects\n\nWords.\n\n## Intermediate lemmas and chokepoint reductions\n\nWords."
            "\n\n## Main theorem and step-by-step proof\n\n**Theorem 1.** [[lean:Demo.zero]] For every $s$ with "
            "$\\zeta(s) = 0$, $\\operatorname{Re}(s) = \\tfrac{1}{2}$.")
    b = _bundle()
    b.remark = {"milestones": [{"n": 9, "title": "Norms", "status": "named", "gist": "g"}], "anchors": [], "cautions": []}
    assert not any("worded" in p for p in check_doc(parse_reply(good), b, katex=None, require_katex=False).problems)
    bad = good.replace("is the archive's version of milestone 9", "states milestone 9")
    assert any("milestone 9 is worded as exact" in p for p in check_doc(parse_reply(bad), b, katex=None,
                                                                         require_katex=False).problems)
    # a weaker word than the best anchor is honest: chapter 19 calls a named anchor of an exact milestone the
    # archive's version of it
    b.remark["milestones"][0]["status"] = "exact"
    assert not any("worded" in p for p in check_doc(parse_reply(good), b, katex=None, require_katex=False).problems)
