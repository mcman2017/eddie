"""The decompiler end to end, offline: bundles from a synthetic cone, the mock and the local provider
(a fake llm-gateway speaking SSE through httpx.MockTransport), the preview store, resume, the API,
the Ember projection, and the Mathlib fetch's tarball rules. Nothing here can reach a network or
the real ledger (see conftest)."""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
from pathlib import Path

import httpx
import pytest

from eddie.config import load_settings
from eddie.decompile import mock as dc_mock
from eddie.decompile.bundle import build_bundle
from eddie.decompile.checks import KatexChecker, KatexUnavailable
from eddie.decompile.estimate import estimate, scenarios
from eddie.decompile.provider import settings_for
from eddie.ingest.build import build_index
from eddie.ingest.cone import build_cone
from eddie.ingest.fetch import FetchError, fetch_mathlib_subset
from eddie.ingest.synthetic import write_sample_tree
from eddie.llm.gateway import EddieLLMGateway
from eddie.pipeline.orchestrator import RunOptions, run
from eddie.pipeline.select import open_cone
from eddie.planner.chapters import chapter_facts

pytestmark = pytest.mark.slow
ROOT = Path(__file__).resolve().parent.parent
try:
    KatexChecker.find(ROOT)
    KATEX = True
except KatexUnavailable:
    KATEX = False


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("decompile")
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
def world(built, tmp_path):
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
    main = facts[-1]["chapter"]
    return data, facts, (main, 1 if main != 1 else 2)


def rows(db: Path, sql: str, *args) -> list[tuple]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [tuple(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def test_a_bundle_carries_exact_lean_text_and_no_statistics(world):
    data, facts, (main, _) = world
    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        b = build_bundle(con, facts[-1]["slug"], profile="local", facts=facts)
    finally:
        con.close()
    assert b.chapter == main and b.own
    assert any(d.role == "final theorem" for d in b.own)
    assert all(d.text.lstrip().startswith(("theorem", "lemma", "def", "abbrev", "structure", "class", "inductive", "instance",
                                           "@[", "private", "protected", "noncomputable", "axiom", "opaque"))
               for d in b.decls), [d.text[:30] for d in b.decls]
    text = b.render()
    context = b.render_context()
    assert "MATHEMATICAL SOURCE" in text and "```lean" in text
    assert not re.search(r"\d[\d,]*\s+(live\s+)?declarations|\d\s*%|dominat|gates\s+\d", context), context
    assert b.sha256 == b.sha256 and len(b.sha256) == 64  # deterministic, cheap to compare


def test_a_mock_run_writes_versions_to_the_preview_only_and_resumes_for_free(world, tmp_path):
    data, facts, chapters = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    opts = RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters, passes=2, provider="mock", katex=KATEX,
                      products=("chapters",))
    summary = run(settings, opts, log=lambda *_: None)
    assert summary.calls == 4 and not summary.stopped
    got = rows(db, "SELECT chapter, version, pass, status, provider, model, source FROM proof_chapters ORDER BY chapter, version")
    assert len(got) == 4 and {r[3] for r in got} == {"passing"} and {r[4] for r in got} == {"mock"} and {r[5] for r in got} == {"mock"}
    assert {r[6] for r in got} == {"mock"}  # labelled by the backend that answered
    assert rows(db, "SELECT COUNT(*) FROM proof_bundles")[0][0] == 2
    review = rows(db, "SELECT review_md, proof_md FROM proof_chapters WHERE pass = 2")
    assert all(r[0] and "## Review" not in r[1] for r in review)  # notes kept apart from the chapter
    assert not (data / "state" / "eddie_artifacts.sqlite").exists()  # the canonical database is never touched
    again = run(settings, opts, log=lambda *_: None)
    assert again.calls == 0  # every pass is a done step: nothing is sent twice
    assert len(rows(db, "SELECT id FROM proof_chapters")) == 4


def _sse(text: str, *, prompt: int = 900, completion: int = 700, finish: str = "stop", chunks: int = 5) -> bytes:
    step = max(1, len(text) // chunks)
    out = []
    for i in range(0, len(text), step):
        out.append({"id": "chatcmpl-x", "model": "gemma4-prod:20260910", "choices": [{"index": 0, "delta": {"content": text[i:i + step]}}]})
    out.append({"id": "chatcmpl-x", "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
    out.append({"id": "chatcmpl-x", "choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                                                             "total_tokens": prompt + completion}})
    return ("".join(f"data: {json.dumps(c)}\n\n" for c in out) + "data: [DONE]\n\n").encode()


def _as_body(payload: dict) -> dict:
    """The chat-completions request, read back into the shape the mock responder knows."""
    system = next((m["content"] for m in payload["messages"] if m["role"] == "system"), "")
    user = [p for m in payload["messages"] if m["role"] == "user" for p in m["content"]]
    return {"instructions": system, "input": [{"content": [{"type": "input_text", "text": p["text"]} for p in user]}]}


def test_a_local_run_streams_through_the_gateway_waits_out_its_503s_and_never_builds_ember(world, tmp_path, monkeypatch):
    data, facts, chapters = world
    import eddie.llm.adapters.ember as ember_mod

    def no_ember(*_a, **_k):
        raise AssertionError("the Ember adapter was constructed for a local run")

    monkeypatch.setattr(ember_mod.EmberAdapter, "__init__", no_ember)
    env = {**os.environ, "DGX_TEXT_BASE_URL": "http://gateway.invalid/v1", "DGX_TEXT_MODEL": "gemma4-prod:20260910"}
    settings = settings_for(load_settings(env), "local")
    seen: list[dict] = []
    script = iter(["busy", "preempted"])  # the gateway first says no twice, then answers

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        assert request.url.path.endswith("/chat/completions") and payload["stream"] is True
        step = next(script, "ok")
        if step == "busy":
            return httpx.Response(503, json={"error": "capacity"}, headers={"retry-after": "3"})
        if step == "preempted":
            frame = {"error": {"message": "preempted", "reason": "private_active", "retry_after_s": 5}}
            return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode(),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, content=_sse(dc_mock.respond(_as_body(payload))), headers={"content-type": "text/event-stream"})

    waits: list[float] = []

    async def fake_sleep(s: float) -> None:
        waits.append(s)

    def factory(s):
        return EddieLLMGateway(s, dgx_transport=httpx.MockTransport(handler), sleep=fake_sleep)

    db = tmp_path / "preview.sqlite"
    opts = RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=2, provider="local", katex=KATEX,
                      products=("chapters",))
    asyncio.run(_run(settings, opts, factory))
    assert waits[:2] == [3.0, 5.0]  # Retry-After honoured, then the preempted frame's own wait
    assert all(p["max_tokens"] == 8_192 and p["reasoning_effort"] == "medium" for p in seen)
    got = rows(db, "SELECT pass, status, provider, model, input_tokens, output_tokens, cost_nano, source FROM proof_chapters "
                   "ORDER BY version")
    assert [r[:4] for r in got] == [(1, "passing", "local", "gemma4-prod:20260910"), (2, "passing", "local", "gemma4-prod:20260910")]
    assert all(r[4] == 900 and r[5] == 700 and r[6] == 0 and r[7] == "gemma4" for r in got)  # real usage, nothing charged
    assert not settings.ledger_path.exists()
    assert all(r[0].endswith(":gemma4=gemma4-prod:20260910:r=medium") for r in rows(db, "SELECT step_key FROM proof_chapters"))
    # another reasoning setting is another computation: fresh steps, and thinking switched off on the wire
    seen.clear()
    off = settings_for(load_settings({**env, "DGX_REASONING_EFFORT": "none"}), "local")
    asyncio.run(_run(off, opts, factory))
    assert seen and all(p["reasoning_effort"] == "none" for p in seen)
    assert len(rows(db, "SELECT id FROM proof_chapters WHERE step_key LIKE '%:r=none'")) == 2


async def _run(settings, opts, factory):
    from eddie.pipeline.orchestrator import run_phase

    return await run_phase(settings, opts, gateway_factory=factory, log=lambda *_: None)


def test_a_reply_cut_off_at_the_cap_is_retried_tighter_and_never_shown(world, tmp_path):
    data, facts, chapters = world
    env = {**os.environ, "DGX_TEXT_BASE_URL": "http://gateway.invalid/v1"}
    settings = settings_for(load_settings(env), "local")
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        user = payload["messages"][-1]["content"][0]["text"]
        sent.append(user)
        if len(sent) == 1:  # the first answer stops at the output cap
            return httpx.Response(200, content=_sse("HEADLINE: cut\n\n## Mathematical goal", completion=8_192, finish="length"),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, content=_sse(dc_mock.respond(_as_body(payload))), headers={"content-type": "text/event-stream"})

    db = tmp_path / "preview.sqlite"
    opts = RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=1, provider="local", katex=KATEX)
    asyncio.run(_run(settings, opts, lambda s: EddieLLMGateway(s, dgx_transport=httpx.MockTransport(handler))))
    assert "cut off at the output limit" in sent[1]  # the retry asks for a shorter answer
    got = rows(db, "SELECT status, finish, problems FROM proof_chapters ORDER BY version")
    assert got[0][0] == "failed" and got[0][1] == "length" and "cut off" in got[0][2]
    assert got[1][0] == "passing"


def test_the_api_serves_the_newest_passing_proof_only_from_the_preview(world, tmp_path, monkeypatch):
    data, facts, chapters = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    run(settings, RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=2, provider="mock",
                             katex=KATEX), log=lambda *_: None)
    from fastapi.testclient import TestClient

    from eddie.api.app import create_app

    slug = next(f["slug"] for f in facts if f["chapter"] == chapters[0])
    plain = TestClient(create_app()).get(f"/api/chapters/{slug}").json()
    assert plain["proof"] is None  # no EDDIE_PROOF_DB: production is unchanged
    monkeypatch.setenv("EDDIE_PROOF_DB", str(db))
    client = TestClient(create_app())
    detail = client.get(f"/api/chapters/{slug}").json()
    proof = detail["proof"]
    assert proof["version"] == 2 and proof["provider"] == "mock" and len(proof["sections"]) == 4
    assert proof["source"] and all("text" in s for s in proof["source"])
    tagged = set(re.findall(r"\[\[lean:([^\]]+)\]\]", " ".join(s["md"] for s in proof["sections"])))
    assert tagged <= set(proof["refs"])  # every tag resolves for the chips
    listed = {c["slug"]: c["has_proof"] for c in client.get("/api/chapters").json()["chapters"]}
    assert listed[slug] is True and sum(listed.values()) == 1


def test_the_projection_prices_passes_and_extras_without_sending_anything(world):
    data, facts, chapters = world
    est = estimate(load_settings(), chapters=chapters, max_passes=3)
    assert {c["chapter"] for c in est.chapters} == set(chapters)
    sc = {s["name"]: s for s in scenarios(est, 3)}
    one, two, three = sc["1 pass"], sc["2 passes"], sc["3 passes"]
    assert one["calls"] == len(chapters) and two["calls"] == 2 * len(chapters) and three["calls"] == 3 * len(chapters)
    assert 0 < one["expected_nano"] < two["expected_nano"] < three["expected_nano"]
    for s in sc.values():
        assert s["expected_nano"] <= s["high_nano"] <= s["worst_nano"]
    assert sc["+ high-effort passes"]["calls"] == len(chapters) and "+ lemma deep dives" in sc


def _tarball(members: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
    return buf.getvalue()


def test_the_mathlib_fetch_keeps_only_wanted_lean_files(tmp_path):
    rev = "a" * 40
    top = f"mathlib4-{rev}/"
    blob = _tarball({
        top + "Mathlib/NumberTheory/LSeries/Demo.lean": b"def demo : Nat := 1\n",
        top + "Mathlib/NumberTheory/LSeries/notes.md": b"not lean",
        top + "Mathlib/Topology/Other.lean": b"def other : Nat := 2\n",
        top + "Mathlib/NumberTheory/LSeries/../../../escape.lean": b"def bad : Nat := 3\n",
    }, links=(top + "Mathlib/NumberTheory/LSeries/link.lean",))
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=blob))
    src = asyncio.run(fetch_mathlib_subset(rev, tmp_path / rev, ("Mathlib/NumberTheory/LSeries/",), log=lambda *_: None,
                                           transport=transport))
    kept = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
    assert kept == ["Mathlib/NumberTheory/LSeries/Demo.lean"]
    manifest = json.loads((tmp_path / rev / "manifest.json").read_text())
    assert manifest["files"] == 1 and len(manifest["sha256"]) == 64
    with pytest.raises(FetchError, match="full 40-character"):
        asyncio.run(fetch_mathlib_subset("main", tmp_path / "x", ("Mathlib/",), log=lambda *_: None, transport=transport))


def test_the_report_puts_the_proof_beside_the_served_text(world, tmp_path):
    from eddie.decompile.report import write_reports

    data, facts, chapters = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    run(settings, RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=2, provider="mock",
                             katex=KATEX), log=lambda *_: None)
    out = tmp_path / "reports"
    (out).mkdir()
    slug = next(f["slug"] for f in facts if f["chapter"] == chapters[0])
    (out / f"after-{slug}-proof.png").write_bytes(b"png")
    written = write_reports(db, [chapters[0], 99], out, artifacts_db=data / "state" / "eddie_artifacts.sqlite")
    assert [p.name for p in written] == [f"ch{chapters[0]}_report.md"]  # chapter 99 has no versions: no file
    text = written[0].read_text()
    for needle in ("**Shown:** version 2", "mock rehearsal text, not written by a model", "## The proof chapter",
                   "## Before: the chapter as the site serves it today", "## The Lean source the proof was written from",
                   "review notes", "R3's audit of this version", f"after-{slug}-proof.png", "| 1 | 1 | mock | passing |",
                   "| 2 | 2 | mock | passing (shown) |"):
        assert needle in text, needle
    assert "## Mathematical goal and intuition" in text and "(no stored chapter text)" in text
    from eddie.decompile.report import _who

    ember = {"source": "ember", "cost_nano": 7_185_000, "input_tokens": 45_510, "output_tokens": 5_268,
             "response_id": "resp_demo"}
    assert "(muse-ember-1.0, R3) for $0.007185" in _who(ember, "R3")  # an R3 review is not credited to R4
    assert "(muse-ember-1.0, R4)" in _who(ember)


def test_the_spend_menu_prices_six_products_from_the_same_model(world):
    from eddie.decompile.estimate import MENU, menu_rows

    data, facts, chapters = world
    est = estimate(load_settings(), chapters=chapters, max_passes=3, menu=True)
    rows = menu_rows(est)
    assert len(rows) == len(MENU) + 1 and rows[-1]["name"] == "All six"
    for r in rows[:-1]:
        assert r["calls"] > 0 and 0 < r["expected_nano"] <= r["high_nano"] <= r["worst_nano"], r
    assert rows[-1]["calls"] == sum(r["calls"] for r in rows[:-1])
    assert rows[-1]["expected_nano"] == sum(r["expected_nano"] for r in rows[:-1])


def test_a_resumed_refine_is_told_the_problems_todays_checks_find(world, tmp_path, monkeypatch):
    import dataclasses

    import eddie.decompile.run as run_mod

    data, facts, chapters = world
    settings = settings_for(load_settings(), "mock")
    db = tmp_path / "preview.sqlite"
    opts = RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=1, provider="mock", katex=KATEX,
                      products=("chapters",))
    assert run(settings, opts, log=lambda *_: None).calls == 1  # pass 1 is stored as passing
    told: list[list[str]] = []
    real_input = run_mod.prompts.refine_input

    def spy(*a, **k):
        told.append(k["problems"])
        return real_input(*a, **k)

    monkeypatch.setattr(run_mod, "recheck", lambda *_a, **_k: ["a rule added since"])
    monkeypatch.setattr(run_mod.prompts, "refine_input", spy)
    summary = run(settings, dataclasses.replace(opts, passes=2), log=lambda *_: None)
    assert summary.calls == 1 and told == [["a rule added since"]]  # pass 1 resumed for free, its new problem passed on


def test_a_refine_reply_without_a_headline_keeps_the_previous_one(world, tmp_path, monkeypatch):
    import eddie.decompile.mock as mock_mod

    real = mock_mod.respond

    def no_headline(body):
        text = real(body)
        return re.sub(r"^HEADLINE: .*\n", "", text, flags=re.M) if "· refine" in (body.get("instructions") or "") else text

    monkeypatch.setattr(mock_mod, "respond", no_headline)
    data, facts, chapters = world
    db = tmp_path / "preview.sqlite"
    opts = RunOptions(phase="decompile", concurrency=1, db=db, chapters=chapters[:1], passes=2, provider="mock", katex=KATEX)
    run(settings_for(load_settings(), "mock"), opts, log=lambda *_: None)
    (h1, s1, w1), (h2, s2, w2) = rows(db, "SELECT headline, status, warnings FROM proof_chapters ORDER BY version")
    assert s2 == "passing" and h2 == h1 and "version 1's was kept" in w2
