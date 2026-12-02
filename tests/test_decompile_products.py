"""The decompiler's four products end to end, offline: chapters, R3 audits and their fix round, worked
examples and the summary, on the mock backend and on an Ember-mode gateway whose transport is an
`httpx.MockTransport` (the real governor, ledger and wire checks, at $0). Also the guards that keep a
paid run honest: no answer is paid for twice (a fresh database, a crash, a mock step), every row is
labelled by the backend that answered, broken products stop, the dry run sends and writes nothing, the
audit catches forged rows, and promote ships Ember rows only, as statements, with ledger receipts."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import shutil
import sqlite3
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from eddie.config import load_settings
from eddie.decompile import mock as dc_mock
from eddie.decompile.checks import KatexChecker, KatexUnavailable
from eddie.decompile.provider import settings_for
from eddie.decompile.store import ProofStore, latest_passing, shown_versions
from eddie.ingest.build import build_index
from eddie.ingest.cone import build_cone
from eddie.ingest.synthetic import write_sample_tree
from eddie.llm.gateway import EddieLLMGateway
from eddie.pipeline.orchestrator import RunOptions, audit, run, run_phase
from eddie.pipeline.select import open_cone
from eddie.planner.chapters import chapter_facts
from tests.test_pipeline import FakeEmber, live, ok_payload

pytestmark = pytest.mark.slow
ROOT = Path(__file__).resolve().parent.parent
try:
    KatexChecker.find(ROOT)
    KATEX = True
except KatexUnavailable:
    KATEX = False
ALL = ("chapters", "audit", "examples", "summary")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("products")
    write_sample_tree(root / "tree", scale=2)
    index = root / "index.sqlite"
    build_index(root / "tree", index, workers=1, log=lambda *_: None)
    con = sqlite3.connect(index)
    names = [r[0] for r in con.execute("SELECT full_name FROM decls WHERE full_name IS NOT NULL")]
    con.close()
    spine = root / "spine.tsv.gz"
    with gzip.open(spine, "wt") as fh:
        fh.writelines(f"{n}\tthm\n" for n in names if not n.startswith("Edge."))
    cone = root / "cone.sqlite"
    build_cone(index, cone, spine_path=spine, workers=1, log=lambda *_: None)
    return index, cone


@pytest.fixture
def world(built):
    index, cone = built
    data = Path(os.environ["EDDIE_DATA_DIR"])
    (data / "index").mkdir(parents=True, exist_ok=True)
    shutil.copy(index, data / "index" / "eddie_index.sqlite")
    shutil.copy(cone, data / "index" / "eddie_cone.sqlite")
    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        facts = chapter_facts(con)
    finally:
        con.close()
    return data, facts


def rows(db: Path, sql: str, *args) -> list[tuple]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [tuple(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def quiet(*_):
    return None


def ember_run(settings, opts, factory):
    return asyncio.run(run_phase(settings, opts, gateway_factory=factory, log=quiet))


def opts_for(db, provider, **kw):
    return RunOptions(phase="decompile", concurrency=1, db=db, provider=provider, katex=KATEX, **kw)


# --- the products on the $0 mock ---------------------------------------------------------------------------


def test_every_product_runs_on_the_mock_and_a_second_run_sends_nothing(world, tmp_path):
    data, facts = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    first = run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet)
    assert first.stopped is None, first
    n = len(facts)
    assert rows(db, "SELECT COUNT(*) FROM proof_chapters WHERE status = 'passing' AND source = 'mock'")[0][0] == n
    assert rows(db, "SELECT COUNT(*), MIN(verdict) FROM proof_audits WHERE status = 'passing'") == [(n, "faithful")]
    assert rows(db, "SELECT COUNT(*) FROM proof_examples WHERE status = 'passing'")[0][0] >= 1  # the analytic chapters
    (steps, source), = rows(db, "SELECT steps, source FROM proof_summaries WHERE status = 'passing'")
    assert source == "mock" and [s["step"] for s in json.loads(steps)] == list(range(1, n + 1))
    again = run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet)
    assert again.calls == 0 and again.stopped is None  # every product's step is done: nothing is sent twice


def test_a_provider_the_gateway_does_not_serve_stops_before_anything_is_stored(world, tmp_path):
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    summary = run(settings, opts_for(db, "ember", passes=1), log=quiet)
    assert summary.stopped and summary.hard and summary.calls == 0
    assert "refusing to label" in summary.stopped


def test_an_audit_that_is_never_satisfied_gets_one_fix_round_and_one_reaudit(world, tmp_path, monkeypatch):
    data, facts = world

    def strict(text: str) -> str:
        name = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M)[0]
        return f"VERDICT: needs_fix\n\n## Notes\n\n- [[lean:{name}]] needs_fix: [mock] a hypothesis differs from the Lean."

    monkeypatch.setattr(dc_mock, "_audit", strict)
    _distinct_revisions(monkeypatch)  # a fix that rewrites nothing is not re-audited (test_a_fix_that_changes_nothing...)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    opts = opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit"))
    assert run(settings, opts, log=quiet).stopped is None
    assert rows(db, "SELECT round, verdict FROM proof_audits ORDER BY id") == [(1, "needs_fix"), (2, "needs_fix")]
    assert rows(db, "SELECT pass FROM proof_chapters ORDER BY version") == [(1,), (2,)]  # the draft, then one fix
    fixed = rows(db, "SELECT step_key FROM proof_chapters WHERE pass = 2")[0][0]
    assert ":fix:" in fixed
    assert run(settings, opts, log=quiet).calls == 0  # a re-audit's findings are shown, never fixed again


# --- an Ember-mode gateway on a mock transport ----------------------------------------------------------------


def test_an_ember_run_labels_every_row_from_the_reply_and_passes_the_audit(world, tmp_path):
    data, facts = world
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    summary = ember_run(settings, opts_for(db, "ember", passes=2, chapters=picked, products=ALL), factory)
    assert summary.stopped is None, summary
    for table in ("proof_chapters", "proof_audits", "proof_summaries"):
        assert {r[0] for r in rows(db, f"SELECT source FROM {table}")} == {"ember"}, table
    assert audit(settings, db=db) == []
    tags = rows(settings.ledger_path, "SELECT tag FROM calls WHERE state = 'settled'")
    assert len(tags) == len({t[0] for t in tags}) == len(fake.bodies)  # every call paid once, each under its own tag
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    shown = latest_passing(con, facts[-1]["slug"])
    con.close()
    assert shown is not None and shown["source"] == "ember"


def test_a_fresh_database_reuses_what_the_ledger_already_paid_for(world, tmp_path):
    data, facts = world
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    picked = (facts[-1]["chapter"],)
    first = tmp_path / "one.sqlite"
    ember_run(settings, opts_for(first, "ember", passes=2, chapters=picked, products=("chapters",)), factory)
    paid = len(fake.bodies)
    assert paid >= 2
    second = tmp_path / "two.sqlite"  # a new --db, or a restored backup: the ledger still knows every slot
    summary = ember_run(settings, opts_for(second, "ember", passes=2, chapters=picked, products=("chapters",)), factory)
    assert summary.stopped is None and len(fake.bodies) == paid and summary.calls == 0
    assert rows(second, "SELECT call_id FROM proof_chapters ORDER BY version") == \
        rows(first, "SELECT call_id FROM proof_chapters ORDER BY version")
    assert audit(settings, db=second) == []


def test_a_mock_step_never_stands_in_for_an_ember_one(world, tmp_path):
    data, facts = world
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    mock = settings_for(load_settings(), "mock")
    run(mock, opts_for(db, "mock", passes=2, chapters=picked, products=("chapters",), profile="ember"), log=quiet)
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    ember_run(settings, opts_for(db, "ember", passes=2, chapters=picked, products=("chapters",)), factory)
    assert len(fake.bodies) == 2  # both passes were paid for and written by Ember, whatever the mock left behind
    assert rows(db, "SELECT source, COUNT(*) FROM proof_chapters GROUP BY source ORDER BY source") == [("ember", 2), ("mock", 2)]


def test_a_paid_product_whose_replies_fail_their_checks_stops_after_two(world, tmp_path):
    data, facts = world

    def nonsense(body, _n):
        if (body.get("instructions") or "").startswith("EDDIE-DECOMPILE-AUDIT"):
            return httpx.Response(200, json=ok_payload(body, "I cannot audit this."))
        return None

    fake = FakeEmber(nonsense)
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    db = tmp_path / "preview.sqlite"
    picked = tuple(f["chapter"] for f in facts[-2:])
    ember_run(settings, opts_for(db, "ember", passes=1, chapters=picked, products=("chapters", "audit")), factory)
    audits = [b for b in fake.bodies if b["instructions"].startswith("EDDIE-DECOMPILE-AUDIT")]
    assert len(audits) == 2  # the first chapter is the canary: its two bad replies stop the product
    assert rows(db, "SELECT COUNT(*) FROM proof_audits WHERE status = 'failed'")[0][0] == 2


def test_a_slot_is_never_paid_for_more_than_three_times(world, tmp_path):
    data, facts = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    opts = opts_for(db, "mock", passes=1, chapters=picked, products=("chapters",))
    run(settings, opts, log=quiet)
    con = sqlite3.connect(db)
    con.execute("UPDATE pipeline_steps SET status = 'failed', attempts = 3 WHERE kind = 'call'")
    con.execute("UPDATE pipeline_steps SET status = 'pending' WHERE kind = 'decompile'")
    con.execute("DELETE FROM proof_chapters")
    con.commit()
    con.close()
    again = run(settings, opts, log=quiet)
    assert again.calls == 0
    (error,), = rows(db, "SELECT error FROM pipeline_steps WHERE kind = 'decompile'")
    assert "already tried 3 times" in error


def test_a_call_refused_at_the_cap_does_not_use_up_a_slots_attempts(world, tmp_path):
    """Micro-batches stop at their cap again and again. A reservation the ledger refused was never sent, so it
    must not count toward the three attempts a slot may be paid for."""
    data, facts = world
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data, EDDIE_RUN_CAP_USD="0.0001")  # no hold fits
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    opts = opts_for(db, "ember", passes=1, chapters=picked, products=("chapters",))
    for _ in range(4):
        stopped = ember_run(settings, opts, factory)
        assert stopped.stop_kind == "budget:run" and not stopped.hard and stopped.calls == 0
    assert not fake.bodies
    assert rows(db, "SELECT attempts, status FROM pipeline_steps WHERE kind = 'call'") == [(0, "pending")]
    settings, factory = live(fake, EDDIE_DATA_DIR=data)  # a batch with room
    done = ember_run(settings, opts, factory)
    assert done.stopped is None and done.calls == 1 and len(fake.bodies) == 1
    assert done.process_cap_nano == 100_000_000 and done.as_json()["stop_kind"] is None
    assert [o for o in done.outcomes if o["product"] == "chapter-result"] == [
        {"product": "chapter-result", "chapter": picked[0], "ok": True}]


def test_resume_at_cap_admits_a_selection_larger_than_one_batch(world, tmp_path):
    from eddie.decompile.estimate import forecast_products

    data, facts = world
    settings, _ = live(FakeEmber(), EDDIE_DATA_DIR=data)
    kw = dict(provider="ember", chapters=None, passes=2, products=ALL, r3_fix=2, db=tmp_path / "none.sqlite",
              profile=None, phase="decompile", r3_effort="high")
    hold = forecast_products(settings, cap_nano=10**12, **kw).largest_hold[0]
    assert hold > 0
    tight = forecast_products(settings, cap_nano=hold + 1, **kw)  # one call fits; the whole selection does not
    assert not tight.fits and tight.batch_refusal(settings.batch_cap_nano) is None
    assert tight.batch_refusal(hold - 1) is not None  # a batch smaller than the largest hold can never send it
    assert forecast_products(settings, cap_nano=hold - 1, **kw).batch_refusal(settings.batch_cap_nano) is not None


# --- provenance, enforced by the store ----------------------------------------------------------------------


def _row(**kw):
    base = dict(slug="s", chapter=1, title="t", pass_=1, status="passing", source="ember", provider="ember", backend="ember",
                model="muse-ember-1.0", headline="h", proof_md="## x\n\nbody", review_md=None, problems=[], warnings=[],
                stats={}, bundle_sha256="b" * 64, step_key="k", call_id="c1", response_id="resp_real", finish="completed",
                input_tokens=1, output_tokens=1, reasoning_tokens=0, cost_nano=5, shadow_nano=5, latency_ms=1,
                prompt_version="t")
    return {**base, **kw}


@pytest.mark.parametrize("bad", [
    {"backend": "mock"},  # an Ember label on a mock reply
    {"response_id": "resp_mock_0123"},  # a mock reply's id
    {"cost_nano": 0},  # an Ember call that cost nothing
    {"source": "gemma4", "provider": "local", "backend": "dgx", "model": "qwen3.6:27b", "cost_nano": 0},
    {"source": "gemma4", "provider": "local", "backend": "dgx", "model": "gemma4-prod", "cost_nano": 3},
])
def test_the_store_refuses_a_row_whose_label_does_not_match_who_answered(tmp_path, bad):
    store = ProofStore(tmp_path / "p.sqlite")
    store.put_bundle("b" * 64, "s", "ember", {"decls": [], "mathlib": []})
    with pytest.raises(sqlite3.IntegrityError, match="source does not match"):
        store.add_version(**_row(**bad))


def test_one_answer_is_one_version_even_when_stored_twice(tmp_path):
    store = ProofStore(tmp_path / "p.sqlite")
    store.put_bundle("b" * 64, "s", "ember", {"decls": [], "mathlib": []})
    a = store.add_version(**_row())
    b = store.add_version(**_row())  # a resume after a crash between storing and marking the step done
    assert a.id == b.id and len(store.versions("s")) == 1


def test_the_audit_catches_a_forged_or_altered_proof_row(world, tmp_path):
    data, facts = world
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    ember_run(settings, opts_for(db, "ember", passes=1, chapters=picked, products=("chapters", "audit")), factory)
    assert audit(settings, db=db) == []
    con = sqlite3.connect(db)
    con.execute("UPDATE proof_audits SET cost_nano = cost_nano + 1")
    con.execute("UPDATE proof_chapters SET response_id = 'resp_someone_else'")
    con.commit()
    con.close()
    problems = audit(settings, db=db)
    assert any("cost" in p for p in problems) and any("response id" in p for p in problems)
    assert audit(settings, db=tmp_path / "missing.sqlite") == [f"no database at {tmp_path / 'missing.sqlite'}: nothing was audited"]


# --- the dry run --------------------------------------------------------------------------------------------


def test_the_dry_run_builds_no_gateway_reads_no_key_and_writes_nothing(world, tmp_path, monkeypatch, capsys):
    from eddie.cli import main
    from eddie.llm import governor

    def forbidden(*_a, **_k):
        raise AssertionError("a dry run built a gateway or a governor")

    monkeypatch.setattr(EddieLLMGateway, "__init__", forbidden)
    monkeypatch.setattr(governor.SpendGovernor, "__init__", forbidden)
    db = tmp_path / "preview.sqlite"
    code = main(["decompile", "run", "--provider", "ember", "--dry-run", "--chapters", "all", "--passes", "3",
                 "--db", str(db), "--max-spend-usd", "1.25"])
    out = capsys.readouterr().out
    assert code == 0 and "FITS" in out and "chapters" in out and "summary" in out
    assert not db.exists() and not load_settings().ledger_path.exists()


def test_the_forecast_refuses_a_call_whose_hold_exceeds_what_the_phase_has_left():
    """The governor reserves a call's input upper bound at max_output before sending it. A forecast that compared only
    the expected cost said FITS for a run whose first call it would refuse (chapter 16's review, 2026-11-28)."""
    from dataclasses import replace

    from eddie.decompile.estimate import CallCost, ProductForecast, ProductRow, render_products

    m = 1_000_000  # nano-USD: a tenth of a cent
    audit = CallCost(chapter=16, kind="audit", bound=1, max_out=1, expected_nano=7 * m, high_nano=12 * m,
                     worst_nano=30 * m)
    fix = CallCost(chapter=16, kind="fix", bound=1, max_out=1, expected_nano=7 * m, high_nano=11 * m, worst_nano=22 * m)
    rows = [ProductRow("audit"), ProductRow("fix round")]
    rows[0].add(audit)
    rows[1].add(fix, (0.4, 0.7, 1.0))
    rows[1].add(audit, (0.4, 0.7, 1.0))
    fc = ProductForecast(provider="ember", rows=rows, phase_spent_nano=688 * m, cap_nano=710 * m, committed_nano=None,
                         lifetime_headroom_nano=None, daily_headroom_nano=None)
    assert fc.expected_with_retries_nano <= fc.remaining_nano  # the expected cost alone fits the $0.022 left
    assert fc.largest_hold == (30 * m, "audit")
    assert not fc.fits and "holds $0.0300" in fc.refusal
    text = "\n".join(render_products(fc))
    assert "REFUSED" in text and "FITS" not in text

    roomy = replace(fc, cap_nano=720 * m)  # $0.032 left: the review is admitted, a fix round and re-review may not be
    assert roomy.fits and roomy.refusal is None
    assert roomy.admit_all_nano == (12 + 11 + 12) * m + (30 - 12) * m  # every high, plus the largest hold above its high
    assert "--max-spend-usd 0.75 admits them all" in "\n".join(render_products(roomy))
    enough = replace(fc, cap_nano=750 * m)
    assert enough.fits and "admits them all" not in "\n".join(render_products(enough))


# --- the checks of the new products ---------------------------------------------------------------------------


def _bundle(text: str = "theorem Demo.zero (s : ℂ) (h : riemannZeta s = 0) : s.re = 1 / 2 := by\n  exact demo"):
    from eddie.decompile.bundle import Bundle, SourceDecl

    d = SourceDecl(label="L1", id=1, name="Demo.zero", kind="theorem", module="M", path="M.lean", lines=(1, 2), chapter=3,
                   chapter_title="T", role="main", imported=False, text=text, truncated=False, context=None)
    return Bundle(slug="t", chapter=3, chapters=20, title="T", tier_label="Foundations", act="Act I", profile="local",
                  budget_bytes=1000, decls=[d], mathlib=[], mathlib_rev=None, mathlib_missing=[], builds_on=[], feeds=[],
                  key_order=[])


EXAMPLE = ("EXAMPLE: the first zero\n\n## Setting\n\nWe illustrate [[lean:Demo.zero]] at the first zero. " + "word " * 60 +
           "\n\n## Worked steps\n\n1. Eddie's table gives $\\gamma_1 = {g}$, so $\\rho_1 = \\tfrac{{1}}{{2}} + {g}\\,i$.\n"
           "2. Its real part is $\\tfrac{{1}}{{2}}$; the trivial zeros {t} play no part. " + "word " * 40 +
           "\n\n## What it shows\n\nAn illustration, not part of the formal proof. " + "word " * 40)


def test_a_worked_example_may_use_only_the_computed_numbers_and_the_right_trivial_zeros():
    from eddie.decompile.example import check_example, parse_example
    from eddie.decompile.facts import compute

    facts, b = compute(), _bundle()
    good = check_example(parse_example(EXAMPLE.format(g="14.134725", t="$s = -2(n+1)$")), b, facts, katex=None,
                         require_katex=False)
    assert good.problems == []
    wrong = check_example(parse_example(EXAMPLE.format(g="14.134815", t="$s = -2(n+1)$")), b, facts, katex=None,
                          require_katex=False)
    assert any("14.134815" in p for p in wrong.problems)
    slip = check_example(parse_example(EXAMPLE.format(g="14.1347", t="$s = -2n$")), b, facts, katex=None, require_katex=False)
    assert any("-2n" in p for p in slip.problems)
    assert not any("the number 14.1347" in p for p in slip.problems)  # a table value rounded to fewer decimals is fine


def test_the_summary_must_follow_the_cone_and_keep_its_outlook_to_the_theorems():
    from eddie.decompile.summary import StepInput, check_summary, parse_summary

    inputs = [StepInput(chapter=c, slug=f"c{c}", title=f"T{c}", act="Act I · Foundations", builds_on=b, headline="h",
                        goal="", statements="", names=["Demo.zero"], origin={"kind": "atlas"})
              for c, b in ((1, []), (2, [(1, "T1")]))]
    words = "word " * 40
    arc = "word " * 150
    out = "word " * 80

    def reply(uses2: str, outlook: str) -> str:
        return (f"TITLE: The proof\n\n## The arc\n\n{arc}\n\n## Step 1 · Chapter 1: T1\n\n{words}\nUses: none\n\n"
                f"## Step 2 · Chapter 2: T2\n\n{words} [[lean:Demo.zero]]\nUses: {uses2}\n\n## Where the reduction leads\n\n{outlook}")

    ok = check_summary(parse_summary(reply("Chapter 1", out)), inputs, katex=None, require_katex=False)
    assert ok.problems == [] and [s["uses"] for s in ok.steps] == [[], [1]]
    stray = check_summary(parse_summary(reply("Chapter 1, Chapter 2", out)), inputs, katex=None, require_katex=False)
    assert any("does not build on" in p for p in stray.problems)
    hype = check_summary(parse_summary(reply("Chapter 1", out + " a breakthrough the community accepted")), inputs,
                         katex=None, require_katex=False)
    assert any("reception" in p for p in hype.problems)


# --- the API ------------------------------------------------------------------------------------------------


def test_the_summary_endpoint_falls_back_to_structure_then_serves_the_written_one(world, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app

    data, facts = world
    plain = TestClient(create_app()).get("/api/summary").json()
    assert plain["source"] == "structure" and len(plain["steps"]) == len(facts) and plain["arc_md"] is None
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet)
    monkeypatch.setenv("EDDIE_PROOF_DB", str(db))
    client = TestClient(create_app())
    got = client.get("/api/summary").json()
    assert got["source"] == "mock" and got["provenance"]["stale"] is False and got["steps"][0]["text_md"]
    assert all(s["has_proof"] for s in got["steps"])
    slug = facts[-1]["slug"]
    chapter = client.get(f"/api/chapters/{slug}").json()["proof"]
    assert chapter["written_by"]["source"] == "mock" and chapter["audit"]["verdict"] == "faithful"
    # a newer chapter version (new content: staleness is by content, not by version number) is shown once R3 has
    # found it at least as faithful as the one shown now, and from then on the summary is stale until written again
    store = ProofStore(db)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    shown = latest_passing(con, slug)
    con.close()
    v = store.add_version(slug=slug, chapter=shown["chapter"], title=shown["title"], pass_=9, status="passing", source="mock",
                          provider="mock", backend="mock", model="mock", headline=shown["headline"] + " (revised)",
                          proof_md=shown["proof_md"], review_md=None, problems=[], warnings=[], stats={},
                          bundle_sha256=shown["bundle_sha256"], step_key=None, call_id=None, response_id=None,
                          finish="completed", input_tokens=1, output_tokens=1, reasoning_tokens=0, cost_nano=0, shadow_nano=0,
                          latency_ms=1, prompt_version="test")
    assert TestClient(create_app()).get("/api/summary").json()["provenance"]["stale"] is False  # not audited yet
    store.add_product("proof_audits", {
        "pillar_slug": slug, "chapter": shown["chapter"], "chapter_version": v.version, "chapter_sha": v.sha, "round": 1,
        "status": "passing", "verdict": "faithful", "notes_md": "- ok", "items": [], "problems": [], "warnings": [],
        "source": "mock", "provider": "mock", "backend": "mock", "model": "mock", "step_key": None, "call_id": None,
        "response_id": None, "finish": "completed", "input_tokens": 1, "output_tokens": 1, "reasoning_tokens": 0,
        "cost_nano": 0, "shadow_nano": 0, "latency_ms": 1, "prompt_version": "test"})
    assert TestClient(create_app()).get("/api/summary").json()["provenance"]["stale"] is True


# --- promote and release ------------------------------------------------------------------------------------


def test_promote_ships_only_ember_rows_as_statements_with_receipts_from_the_ledger(world, tmp_path):
    from eddie.decompile.promote import PromoteError, promote, validate_public

    data, facts = world
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    ember_run(settings, opts_for(db, "ember", passes=1, chapters=picked, products=ALL), factory)
    mock = settings_for(load_settings(), "mock")  # a $0 draft of another chapter in the same preview
    run(mock, opts_for(db, "mock", passes=1, chapters=(facts[0]["chapter"],), products=("chapters",)), log=quiet)
    out = tmp_path / "public.sqlite"
    info = promote(settings, db, out=out, log=quiet)
    assert info["chapters"] == 1 and validate_public(out) == []
    assert {r[0] for r in rows(out, "SELECT source FROM proof_chapters")} == {"ember"}
    texts = [d["text"] for r in rows(out, "SELECT bundle_json FROM proof_bundles") for d in json.loads(r[0])["decls"]]
    assert texts and not any(":=" in t for t in texts)  # statements only: no proof body leaves the host
    ledger = dict(rows(settings.ledger_path, "SELECT id, actual_nano FROM calls"))
    assert all(ledger[c] == cost for c, cost in rows(out, "SELECT call_id, cost_nano FROM ember_calls"))
    host = sqlite3.connect(db)
    host.row_factory = sqlite3.Row
    pub = sqlite3.connect(out)
    pub.row_factory = sqlite3.Row
    assert {k: v["version"] for k, v in shown_versions(host, source="ember").items()} == \
        {k: v["version"] for k, v in shown_versions(pub).items()}
    host.close()
    pub.close()
    con = sqlite3.connect(db)
    con.execute("UPDATE ember_calls SET cost_nano = 1")  # a tampered display copy in the preview: nothing is promoted
    con.commit()
    con.close()
    with pytest.raises(PromoteError, match="receipt differs from the ledger"):
        promote(settings, db, out=tmp_path / "again.sqlite", log=quiet)
    assert not (tmp_path / "again.sqlite").exists()
    full = sqlite3.connect(out)  # a full bundle in a public file is refused by the release's own check
    full.execute("UPDATE proof_bundles SET bundle_json = ?", (json.dumps({"decls": [{"name": "x", "text": "theorem x : P := by simp"}],
                                                                          "mathlib": []}),))
    full.commit()
    full.close()
    assert any("more than its statement" in p for p in validate_public(out))


# --- pinned guards ------------------------------------------------------------------------------------------


def test_the_contest_guards_are_pinned():
    from eddie import config
    from eddie.decompile import run as dc_run
    from eddie.llm import policy
    from eddie.pipeline import orchestrator

    assert config.CONTEST_DISQUALIFICATION_USD == Decimal("10.00")
    assert config.CONTEST_HARD_CEILING_USD == Decimal("9.00")
    assert config.DEFAULT_LIFETIME_CAP_USD == Decimal("9.00")  # $8.00 until the reach pass of 2026-12-02
    assert config.DAILY_OVERRIDE_CEILING_USD == Decimal("5.50")  # what a dated daily cap may ask for, at most
    assert config.DEFAULT_RUN_CAP_USD == config.RUN_CAP_UNCONFIRMED_MAX_USD == Decimal("0.10")
    assert config.RUN_CAP_HARD_CEILING_USD == Decimal("2.00")
    assert config.DEFAULT_DAILY_CAP_USD == Decimal("2.00")
    assert config.HARD_INPUT_TOKEN_LIMIT == 190_000 and config.TIER_BOUNDARY_INPUT_TOKENS == 200_000
    assert config.MIN_MAX_OUTPUT_TOKENS == 16 and config.CONSECUTIVE_FAILURES_TO_TRIP == 5
    assert orchestrator.STRIKES_TO_ABORT == 3 and orchestrator.MAX_SLOT_ATTEMPTS == 3
    assert {r: (sorted(p.efforts), p.max_output_ceiling, p.required_summary) for r, p in policy.REGION_POLICY.items()} == {
        "R1.triage": (["low", "minimal"], 4_096, None),
        "R1.worker": (["high", "low", "medium"], 16_384, None),
        "R2.critic": (["high", "low", "medium"], 4_096, None),
        "R3.arbiter": (["high", "max", "xhigh"], 32_768, "concise"),
        "R4.consolidator": (["high", "medium"], 32_768, None),
    }
    r4, r3 = policy.REGION_POLICY["R4.consolidator"], policy.REGION_POLICY["R3.arbiter"]
    assert all(v <= r4.max_output_ceiling for v in dc_run.MAX_OUTPUT.values())
    assert all(v <= r3.max_output_ceiling for v in dc_run.AUDIT_MAX_OUTPUT.values())
    assert dc_run.AUDIT_EFFORT in r3.efforts and all(e in r4.efforts for e in dc_run.EFFORT.values())


def test_the_decompiler_calls_a_model_only_through_call_slots():
    for path in sorted((ROOT / "eddie" / "decompile").glob("*.py")):
        text = path.read_text()
        for needle in ("EddieLLMGateway(", ".respond(", "caller.call(", "httpx.", "SpendGovernor("):
            assert needle not in text, f"{path.name} uses {needle}"


# --- the mechanical fixes every reply gets before it is checked ($0, meaning unchanged) ----------------------


def test_tags_on_declarations_the_source_does_not_quote_become_plain_names():
    from eddie.decompile.tags import normalize, untag_unquoted

    md, n = untag_unquoted("by [[lean:A.b]], [[lean:Real.c]] and [[lean:Fake.d]]", {"A.b"}, lambda name: name == "Real.c")
    assert n == 1 and md == "by [[lean:A.b]], `Real.c` and [[lean:Fake.d]]"  # an invented name stays for the checks to refuse
    fixed, k = normalize("see [[L2]] and [[M1]] and [[L99]]", {"L2": "A.b", "M1": "Mathlib.c"})
    assert k == 2 and fixed == "see [[lean:A.b]] and [[lean:Mathlib.c]] and [[L99]]"


def test_underscores_inside_text_macros_are_escaped_and_nothing_else_changes():
    from eddie.decompile.latex import escape_text_underscores

    md, n = escape_text_underscores(r"$\text{closed_of_min} \le \operatorname{orth_Split}(x_1)$, `a_b`, $\text{ok\_already}$")
    assert n == 3 and r"\text{closed\_of\_min}" in md and r"\operatorname{orth\_Split}(x_1)" in md
    assert "`a_b`" in md and r"\text{ok\_already}" in md


def test_the_summary_may_not_add_a_hypothesis_its_chapter_never_states():
    from eddie.decompile.summary import StepInput, check_summary, parse_summary

    inputs = [StepInput(chapter=1, slug="c1", title="T1", act="Act I · Foundations", builds_on=[], headline="every character",
                        goal="For every Dirichlet character", statements="", names=[], origin={"kind": "atlas"})]
    reply = ("TITLE: The proof\n\n## The arc\n\n" + "word " * 150 + "\n\n## Step 1 · Chapter 1: T1\n\nFor every primitive "
             "character the strip property holds. " + "word " * 40 + "\nUses: none\n\n## Where the reduction leads\n\n" + "word " * 80)
    doc = check_summary(parse_summary(reply), inputs, katex=None, require_katex=False)
    assert any("'primitive'" in p for p in doc.problems)


# --- what the first live pass taught (2026-11-28): fixes, each pinned ------------------------------------------


@pytest.mark.parametrize("text,flagged", [
    ("A primitive Dirichlet L-function has no zero in the open strip except possibly on the critical line.", False),
    ("The input is a statement about Dirichlet L-functions. It is not nonvanishing on the critical line.", False),
    ("Assuming the half-plane nonvanishing, it deduces that any zero in the strip lies on the line.", False),
    ("There are no zeros in the open strip other than on the line Re(s) = 1/2.", False),
    ("So L(s, χ) is non-vanishing on the critical line.", True),
    ("Hence ζ has no zeros on the critical line.", True),
    ("Therefore ζ(s) has no zeros in the critical strip.", True),
    ("L(s,χ) is nonvanishing in the critical strip.", True),
])
def test_the_zero_location_checks_read_the_whole_clause(text, flagged):
    from eddie.decompile.checks import MISSTATEMENTS

    assert any(p.search(text) for p, _ in MISSTATEMENTS) is flagged


def test_a_failed_version_is_shown_only_when_its_failure_was_a_check_rule_and_it_passes_today():
    from eddie.decompile.store import passes_today
    from tests.test_decompile_units import _round3_bundle, good_text

    b = _round3_bundle()
    from eddie.decompile.parse import parse_reply

    doc = parse_reply(good_text())
    assert passes_today("failed", ["'…' puts the non-vanishing on the critical line; …"], doc.headline, doc.markdown, b)
    assert not passes_today("failed", ["KaTeX cannot render '\\\\foo': …"], doc.headline, doc.markdown, b)
    assert not passes_today("failed", ["the reply was cut off at the output limit"], doc.headline, doc.markdown, b)
    assert not passes_today("failed", [], doc.headline, doc.markdown, b)


def test_failing_drafts_never_stop_the_chapters_of_a_paid_run(world, tmp_path):
    data, facts = world

    def weak_drafts(body, _n):  # every first draft fails a check; the refine passes write what the checks want
        if " · draft" in (body.get("instructions") or ""):
            return httpx.Response(200, json=ok_payload(body, "HEADLINE: x\n\n## Mathematical goal and intuition\n\ntoo short"))
        return None

    fake = FakeEmber(weak_drafts)
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    db = tmp_path / "preview.sqlite"
    picked = tuple(f["chapter"] for f in facts[-2:])
    summary = ember_run(settings, opts_for(db, "ember", passes=2, chapters=picked, products=("chapters",)), factory)
    assert summary.stopped is None, summary
    shown = rows(db, "SELECT COUNT(DISTINCT pillar_slug) FROM proof_chapters WHERE status = 'passing'")[0][0]
    assert shown == 2 and len(fake.bodies) == 4  # two drafts failed in a row, and both chapters still got their refine


def test_an_audit_step_may_be_labelled_by_name_and_a_stored_reply_is_read_again_for_free():
    from eddie.decompile.audit import parse_audit, reread

    notes = "- [[lean:Demo.zero]] faithful: matches.\n- Step Theorem 11 proof needs_fix: Lean passes hReg, not C.reg."
    doc = parse_audit(f"VERDICT: needs_fix\n\n## Notes\n\n{notes}")
    assert [i["ref"] for i in doc.findings] == ["step:Theorem 11 proof"]
    b = _bundle()
    stored = {"verdict": "needs_fix", "notes_md": notes, "problems": ["the verdict says needs_fix, but no bullet says what"]}
    assert reread(stored, b) is not None  # failed under yesterday's parser, passes today: shown, nothing sent
    assert reread({**stored, "problems": ["the reply was cut off at the output limit"]}, b) is None


def test_citing_a_name_is_not_quoting_a_proof_body():
    from eddie.decompile.promote import body_lines, verbatim

    bundle = {"decls": [{"text": "theorem allChi : Every :=\n  UpperTheory.FinalTheorems.everyCharacter"},
                        {"text": "theorem rh : RiemannHypothesis := by\n  exact rh_of_every allChi riemannZeta_two_ne_zero"}]}
    lines = body_lines(bundle)
    assert lines == {"exact rh_of_every allChi riemannZeta_two_ne_zero"}
    assert verbatim("By [[lean:UpperTheory.FinalTheorems.everyCharacter]], applied directly.", lines) == []
    assert verbatim("The proof is `exact rh_of_every allChi riemannZeta_two_ne_zero`.", lines)


def _hyp_bundle():
    from eddie.decompile.bundle import Bundle, SourceDecl

    def decl(i, name, kind, text):
        return SourceDecl(label=f"L{i}", id=i, name=name, kind=kind, module="M", path="M.lean", lines=(i, i), chapter=3,
                          chapter_title="T", role="main", imported=False, text=text, truncated=False, context=None)

    decls = [decl(1, "Demo.Good", "def", "def Good : Prop := ∀ n : ℕ, n = n"),
             decl(2, "Demo.Ty", "abbrev", "abbrev Ty : Type := ℕ"),
             decl(3, "Demo.t4", "theorem", "theorem t4 (h : Demo.Good) : True := trivial"),
             decl(4, "Demo.t5", "theorem", "theorem t5 (h : Demo.Good) : True := trivial"),
             decl(5, "Demo.t6", "theorem", "theorem t6 (f : ℕ → ℕ) : ∃ φ, (φ : Demo.Ty) = f 0 := ⟨_, rfl⟩")]
    return Bundle(slug="t", chapter=3, chapters=20, title="T", tier_label="Foundations", act="Act I", profile="local",
                  budget_bytes=1000, decls=decls, mathlib=[], mathlib_rev=None, mathlib_missing=[], builds_on=[], feeds=[],
                  key_order=[])


def _hyp_problems(t4: str, t5: str) -> list[str]:
    from eddie.decompile.checks import check_doc
    from eddie.decompile.parse import parse_reply

    md = ("HEADLINE: h\n\n## Mathematical goal and intuition\n\nGoal.\n\n## Key definitions and objects\n\n"
          "**Definition 1.** [[lean:Demo.Good]] Good means $n = n$ for every $n$.\n\n"
          "## Intermediate lemmas and chokepoint reductions\n\n**Theorem 6.** [[lean:Demo.t6]] For every $f$ there is "
          "$\\varphi$ with $\\varphi = f(0)$.\n\n## Main theorem and step-by-step proof\n\n" + t4 + "\n\n" + t5)
    return [p for p in check_doc(parse_reply(md), _hyp_bundle(), katex=None, require_katex=False).problems if "drops its hypothesis" in p]


def test_a_named_hypothesis_is_a_prop_and_may_be_named_by_the_block_referred_to():
    named = "**Theorem 4.** [[lean:Demo.t4]] Assume Good [[lean:Demo.Good]]. Then the claim holds."
    # a type ascription `(φ : Ty)` is not a hypothesis, and "the same hypothesis as Theorem 4" names it through Theorem 4
    assert _hyp_problems(named, "**Theorem 5.** [[lean:Demo.t5]] Assume the same hypothesis as Theorem 4. Then it holds.") == []
    # ... but only when Theorem 4 itself names it, and only when that block exists
    unnamed = "**Theorem 4.** [[lean:Demo.t4]] Under a condition, the claim holds for all inputs here."
    assert len(_hyp_problems(unnamed, "**Theorem 5.** [[lean:Demo.t5]] Assume the same hypothesis as Theorem 4. Then it holds.")) == 2
    assert len(_hyp_problems(named, "**Theorem 5.** [[lean:Demo.t5]] Assume the same hypothesis as Theorem 9. Then it holds.")) == 1


# --- Ember pass 2: fix rounds, second opinions, the main line and book v2 (all on the $0 mock) ----------------


def _audit_by_version(needs_fix_until: int):
    """A mock R3 that finds a problem in every version up to `needs_fix_until` and is satisfied after."""
    def audit(text: str) -> str:
        version = int(re.search(r"CHAPTER TO AUDIT \(version (\d+)\)", text).group(1))
        name = re.findall(r"^\[L\d+\] \w+ (\S+)", text, re.M)[0]
        if version <= needs_fix_until:
            return (f"VERDICT: needs_fix\n\n## Notes\n\n- [[lean:{name}]] needs_fix: [mock] finding on version {version}: "
                    "a hypothesis differs from the Lean.")
        return f"VERDICT: faithful\n\n## Notes\n\n- [[lean:{name}]] faithful: [mock] read against its Lean source."
    return audit


def _distinct_revisions(monkeypatch):
    """Mock refines that differ from the version they revise (the plain mock writes the same chapter every time)."""
    real = dc_mock.respond

    def respond(body):
        out = real(body)
        m = re.search(r"CURRENT CHAPTER \(version (\d+)\)", dc_mock._user_text(body))
        return out.replace("HEADLINE: [mock]", f"HEADLINE: [mock] revision of version {m.group(1)},", 1) if m else out

    monkeypatch.setattr(dc_mock, "respond", respond)


def test_fix_rounds_run_until_r3_is_satisfied_and_a_rerun_sends_nothing(world, tmp_path, monkeypatch):
    data, facts = world
    monkeypatch.setattr(dc_mock, "_audit", _audit_by_version(2))  # v1 and v2 need a fix; v3 is faithful
    _distinct_revisions(monkeypatch)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    opts = opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit"), r3_fix=3)
    assert run(settings, opts, log=quiet).stopped is None
    assert rows(db, "SELECT round, verdict FROM proof_audits ORDER BY id") == [(1, "needs_fix"), (2, "needs_fix"),
                                                                              (2, "faithful")]
    assert [(p, json.loads(s).get("fix_round")) for p, s in rows(db, "SELECT pass, stats FROM proof_chapters ORDER BY version")] \
        == [(1, None), (2, 1), (3, 2)]  # the draft, then fix rounds 1 and 2 (pass = passes + round)
    slug = facts[-1]["slug"]
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    assert latest_passing(con, slug)["version"] == 3  # the faithful one is shown
    con.close()
    assert run(settings, opts, log=quiet).calls == 0  # faithful: nothing more to do, and nothing is paid twice


def test_the_rounds_stop_at_the_cap_counted_across_runs(world, tmp_path, monkeypatch):
    data, facts = world
    monkeypatch.setattr(dc_mock, "_audit", _audit_by_version(99))  # never satisfied
    _distinct_revisions(monkeypatch)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit"), r3_fix=1), log=quiet)
    assert len(rows(db, "SELECT id FROM proof_audits")) == 2  # an audit, one fix, its re-audit
    again = run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("audit",), r3_fix=2), log=quiet)
    assert again.calls == 2  # one more round: the fix of the shown version and its re-audit
    assert rows(db, "SELECT MAX(json_extract(stats, '$.fix_round')) FROM proof_chapters")[0][0] == 2
    assert run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("audit",), r3_fix=2),
               log=quiet).calls == 0  # two rounds stand behind the shown version: none is added


def test_a_fix_that_changes_nothing_ends_the_rounds(world, tmp_path, monkeypatch):
    data, facts = world
    monkeypatch.setattr(dc_mock, "_audit", _audit_by_version(99))  # never satisfied, and the plain mock never changes
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    out = run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit"), r3_fix=3), log=quiet)
    assert out.stopped is None and out.calls <= 6  # draft, audit, fix 1, re-audit, fix 2 (the same text): then it stops


def test_a_fix_is_reminded_of_every_earlier_finding(world, tmp_path, monkeypatch):
    data, facts = world
    monkeypatch.setattr(dc_mock, "_audit", _audit_by_version(2))
    _distinct_revisions(monkeypatch)
    sent: list[str] = []
    real = dc_mock.respond

    def spy(body):
        sent.append(dc_mock._user_text(body))
        return real(body)

    monkeypatch.setattr(dc_mock, "respond", spy)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit"), r3_fix=3), log=quiet)
    fixes = [t for t in sent if "CURRENT CHAPTER" in t]
    assert len(fixes) == 2
    assert "finding on version 1" in fixes[0] and "EARLIER R3 FINDINGS" not in fixes[0]
    assert "PROBLEM: R3 audit (needs_fix)" in fixes[1] and "finding on version 2" in fixes[1]
    assert "EARLIER R3 FINDINGS" in fixes[1] and "finding on version 1" in fixes[1].split("EARLIER R3 FINDINGS")[1]


def test_a_second_opinion_at_xhigh_reaudits_a_version_found_faithful_at_high(world, tmp_path):
    data, facts = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    picked = (facts[-1]["chapter"],)
    run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("chapters", "audit")), log=quiet)
    again = run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("audit",), r3_effort="xhigh"),
                log=quiet)
    assert again.calls == 1
    keys = [k for (k,) in rows(db, "SELECT step_key FROM proof_audits ORDER BY id")]
    assert ":e=" not in keys[0] and keys[1].endswith(":e=xhigh")
    assert run(settings, opts_for(db, "mock", passes=1, chapters=picked, products=("audit",), r3_effort="xhigh"),
               log=quiet).calls == 0


def test_a_newer_version_never_replaces_a_better_audited_one(tmp_path):
    from eddie.decompile.store import audit_for, newest_passing

    store = ProofStore(tmp_path / "p.sqlite")
    store.put_bundle("b" * 64, "s", "ember", {"decls": [], "mathlib": []})

    def version(n: int, call: str):
        v = store.add_version(**_row(headline=f"h{n}", proof_md=f"## x\n\nbody {n}", call_id=call, response_id=f"resp_{call}",
                                     step_key=f"k{n}"))
        with sqlite3.connect(store.path) as w:  # trusted as checked (as a promoted row is): this test is about R3's say
            w.execute("UPDATE proof_chapters SET checked_verdict = 'passing' WHERE id = ?", (v.id,))
        return v

    def audit(v, verdict: str, call: str):
        store.add_product("proof_audits", {
            "pillar_slug": "s", "chapter": 1, "chapter_version": v.version, "chapter_sha": v.sha, "round": 1,
            "status": "passing", "verdict": verdict, "notes_md": "- x", "items": [], "problems": [], "warnings": [],
            "source": "ember", "provider": "ember", "backend": "ember", "model": "muse-ember-1.0", "step_key": f"a{call}",
            "call_id": call, "response_id": f"resp_{call}", "finish": "completed", "input_tokens": 1, "output_tokens": 1,
            "reasoning_tokens": 0, "cost_nano": 5, "shadow_nano": 5, "latency_ms": 1, "prompt_version": "t"})

    v1 = version(1, "c1")
    audit(v1, "faithful", "a1")
    v2 = version(2, "c2")
    con = sqlite3.connect(store.path)
    con.row_factory = sqlite3.Row
    assert latest_passing(con, "s")["version"] == 1  # v2 is not audited yet
    assert newest_passing(con, "s")["version"] == 2  # but it is what a run audits next
    audit(v2, "needs_fix", "a2")
    assert latest_passing(con, "s")["version"] == 1  # a worse verdict never replaces a better one
    audit(v2, "faithful", "a3")
    assert latest_passing(con, "s")["version"] == 2  # an equal one does: the newest wins
    assert audit_for(con, "main", v2.sha)["call_id"] == "a3"  # the newest audit of a version has the last word
    con.close()


def _write_test_mainline(data: Path) -> None:
    from eddie.planner.mainline import Anchor, build_mainline, write_mainline

    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        ml = build_mainline(con, anchors=(
            Anchor("riemannHypothesis", "the Riemann hypothesis", "summit"),
            Anchor("Development.Spectral.Trace.critical_line_of_trace", "the trace route", "ceiling"),
            Anchor("Lemmata.Bounds.explicit_bound_contradiction", "the bound", "ceiling")), links=(
            ("riemannHypothesis", "Development.Spectral.Trace.critical_line_of_trace"),
            ("Development.Spectral.Trace.critical_line_of_trace", "Lemmata.Bounds.explicit_bound_contradiction")))
    finally:
        con.close()
    write_mainline(ml, data / "index" / "landscape")


def test_book_v2_writes_the_main_line_then_revises_every_chapter_around_it(world, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app

    data, facts = world
    _write_test_mainline(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    first = run(settings, opts_for(db, "mock", passes=1, products=ALL), log=quiet)  # the book as it stands
    assert first.stopped is None
    v2 = RunOptions(phase="book-v2", concurrency=1, db=db, provider="mock", katex=KATEX, passes=1, r3_fix=3,
                    r3_effort="xhigh", products=("mainline", "chapters", "audit", "summary", "summary-audit"))
    done = run(settings, v2, log=quiet)
    assert done.stopped is None, done
    (ch0,) = rows(db, "SELECT chapter, status FROM proof_chapters WHERE pillar_slug = 'main-line'")
    assert ch0 == (0, "passing")
    keys = [k for (k,) in rows(db, "SELECT step_key FROM proof_chapters WHERE pillar_slug <> 'main-line'")]
    revised = [k for k in keys if re.search(r":m[0-9a-f]{8}:p1:", k)]
    assert len(revised) == len(facts)  # every chapter revised with the main line in its input (the block's hash in its key)
    assert rows(db, "SELECT COUNT(*) FROM proof_audits WHERE step_key LIKE '%:e=xhigh'")[0][0] >= len(facts) + 1
    (inputs,) = rows(db, "SELECT inputs FROM proof_summaries ORDER BY version DESC LIMIT 1")[0]
    assert any(i["kind"] == "mainline" for i in json.loads(inputs))
    assert rows(db, "SELECT verdict, status FROM summary_audits") == [("faithful", "passing")]
    monkeypatch.setenv("EDDIE_PROOF_DB", str(db))
    got = TestClient(create_app()).get("/api/summary").json()
    assert got["provenance"]["stale"] is False and got["review"]["verdict"] == "faithful"
    assert got["mainline"]["text"]["headline"] and got["mainline"]["graph"]["chapters_on_line"]
    assert run(settings, v2, log=quiet).calls == 0  # nothing is sent twice


def test_book_v2_refuses_to_revise_without_a_main_line(world, tmp_path):
    data, facts = world
    _write_test_mainline(data)
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    v2 = RunOptions(phase="book-v2", concurrency=1, db=db, provider="mock", katex=KATEX, passes=1,
                    products=("chapters",))
    out = run(settings, v2, log=quiet)
    assert out.stopped and "main line" in out.stopped and out.calls == 0


def test_summary_figures_stay_out_of_chapter_drawers(world, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app
    from eddie.state.artifacts import ArtifactStore

    data, facts = world
    art = ArtifactStore(data / "state" / "eddie_artifacts.sqlite")
    name = "riemannHypothesis"
    with art.tx() as con:  # a test fixture row
        for origin in ("atlas", "summary:20"):
            con.execute("INSERT INTO witnesses (decl_full_name, kind, title, artifact_sha256, ext, status, source, created_at, "
                        "origin) VALUES (?, 'plot', ?, ?, 'png', 'verified', 'seed', 0, ?)",
                        (name, f"from {origin}", origin.replace(":", "_").ljust(64, "0"), origin))
    client = TestClient(create_app())
    slug = next(f["slug"] for f in facts if f["chapter"] == f["chapters"])
    drawer = client.get(f"/api/chapters/{slug}").json()["witnesses"]
    assert [w["origin"] for w in drawer] == ["atlas"]
    steps = client.get("/api/summary").json()["steps"]
    assert steps[-1]["verified_witnesses"] == 0  # seed rows never count as Ember


def test_an_audit_tag_outside_the_source_becomes_a_plain_name_and_an_invented_one_is_refused():
    from eddie.decompile import audit as audit_mod

    b = _bundle()
    real = {"Demo.zero", "Other.chapter_result"}
    notes = ("VERDICT: faithful\n\n## Notes\n- [[lean:Demo.zero]] faithful: read.\n"
             "- [[lean:Demo.zero]] faithful: as [[lean:Other.chapter_result]] states.\n")
    text, warnings = audit_mod.untag_outside(notes, b, lambda n: n in real)
    assert "`Other.chapter_result`" in text and warnings  # a real declaration outside the source: a plain name
    assert not audit_mod.check_audit(audit_mod.parse_audit(text), b).problems
    invented = notes.replace("Other.chapter_result", "Invented.name")
    text, warnings = audit_mod.untag_outside(invented, b, lambda n: n in real)
    assert "[[lean:Invented.name]]" in text and not warnings  # a name the archive does not have stays, and is refused
    assert audit_mod.check_audit(audit_mod.parse_audit(text), b).problems
