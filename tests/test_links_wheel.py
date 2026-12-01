"""The summary page's link inventory, the `links` and `wheel` phases on the mock backend, and what the API
returns for the wheel's rings and for a declaration's summary-step figure. Offline, $0."""

from __future__ import annotations

import gzip
import hashlib
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from eddie.config import load_settings
from eddie.ingest.build import build_index
from eddie.ingest.cone import build_cone
from eddie.ingest.synthetic import write_sample_tree
from eddie.pipeline.forecast import forecast
from eddie.pipeline.orchestrator import RunOptions, run
from eddie.pipeline.select import open_cone
from eddie.planner import chokepoints
from eddie.planner.summary_links import Link, coverage, page_links, table
from eddie.sandbox.runner import Limits, SandboxRunner
from eddie.state.artifacts import ArtifactStore
from tests.helpers import make_png

# --- the inventory reads the page the way the client does ----------------------------------------------------


def test_page_links_are_exactly_what_the_page_makes_clickable():
    page = {
        "refs": {"A.gz": {"decl_id": 1}, "A.rank": {"decl_id": 2}, "Mathlib.RH": {"decl_id": None}, "A.other": {"decl_id": 9}},
        "arc_md": "The sum [[lean:A.gz]] and an unknown [[lean:Nope.x]] and [[lean:Mathlib.RH]].",
        "horizon_md": "Devices: [[lean:A.rank]].", "outlook_md": "Ends at [[lean:A.gz]].",
        "steps": [{"text_md": "uses [[lean:A.rank]]", "intuition_md": None, "key_ref": "A.gz", "hands_md": "to [[lean:A.other]]",
                   "gate": {"decl_id": 5, "full_name": "A.gate"}},
                  {"text_md": None, "key_ref": None, "gate": None}],
        "mainline": {"text": {"sections": [{"md": "goal [[lean:Mathlib.RH]]"}, {"md": "more [[lean:A.def]] [[lean:A.gz]]"}],
                              "refs": {"A.def": {"decl_id": 7}, "Mathlib.RH": {"decl_id": None}}},
                     "graph": {"nodes": [{"id": 1, "name": "A.gz", "anchor": True}, {"id": 8, "name": "A.via", "anchor": False}]}},
        "crosswalk": {"milestones": [{"anchors": [{"id": 11, "name": "M.a"}, {"id": 12, "name": "M.b"}, {"id": 13, "name": "M.c"},
                                                  {"id": 14, "name": "M.hidden"}]}]},
    }
    links = {x.decl_id: x for x in page_links(page)}
    assert sorted(links) == [1, 2, 5, 7, 9, 11, 12, 13]  # no unknown name, no Mathlib name, no via node, no fourth anchor
    assert links[1].places == ("overview", "key formula", "main-line diagram", "main line, expanded", "horizon and outlook")
    assert links[2].places == ("step text", "horizon and outlook")
    assert links[5] == Link(5, "A.gate", ("gate chip",))
    assert links[9].places == ("step text",)  # a tag inside one of a step's four beats
    assert page_links({}) == []


# --- a synthetic world ---------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("links")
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
    return index, cone, root / "mplcache"


@pytest.fixture
def world(built, tmp_path):
    index, cone, mpl = built
    data = tmp_path / "data"  # conftest points EDDIE_DATA_DIR here
    (data / "index").mkdir(parents=True)
    shutil.copy(index, data / "index" / "eddie_index.sqlite")
    shutil.copy(cone, data / "index" / "eddie_cone.sqlite")
    runner = SandboxRunner(data / "artifacts", limits=Limits(wall_s=60, cpu_s=60), tmp_root=tmp_path / "jobs", mpl_cache=mpl)
    return data, runner


def quiet(*_):
    return None


def rows(db: Path, sql: str, *args) -> list[tuple]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return [tuple(r) for r in con.execute(sql, args)]
    finally:
        con.close()


@pytest.mark.slow
def test_the_links_phase_leaves_no_link_bare_and_a_second_run_sends_nothing(world):
    from eddie.pipeline.links_phase import load_page

    data, runner = world
    settings = load_settings()
    targets = page_links(load_page(data))
    assert targets and all("gate chip" in x.places for x in targets)  # no summary written: the gates are the links
    first = run(settings, RunOptions(phase="links", concurrency=1), sandbox=runner, log=quiet)
    assert first.stopped is None and first.calls > 0, first
    db = data / "state" / "rehearsal.sqlite"
    glossed = {r[0] for r in rows(db, "SELECT decl_full_name FROM triage WHERE source = 'mock'")}
    explained = {r[0] for r in rows(db, "SELECT decl_full_name FROM intuitions WHERE source = 'mock'")}
    assert {x.full_name for x in targets} <= glossed and {x.full_name for x in targets} <= explained
    assert {r[0] for r in rows(db, "SELECT DISTINCT phase FROM pipeline_steps")} == {"links"}
    again = run(settings, RunOptions(phase="links", concurrency=1), sandbox=runner, log=quiet)
    assert again.stopped is None and again.calls == 0
    only = run(settings, RunOptions(phase="links", links_products=("gloss",), db=data / "state" / "gloss.sqlite"),
               sandbox=runner, log=quiet)
    assert only.steps.keys() == {"call", "triage"}  # no figure, no audit


@pytest.mark.slow
def test_the_wheel_phase_reads_unread_chokepoints_heaviest_first(world, monkeypatch):
    from eddie.pipeline.wheel_phase import wheel_batches

    data, runner = world
    monkeypatch.setattr(chokepoints, "CHOKEPOINT_MASS", 2)  # the synthetic tree is small
    con = open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")
    try:
        wanted = [r["full_name"] for r in chokepoints.rows(con)]
        batches = wheel_batches(con, set(), size=3)
        counts = chokepoints.tree_counts(con, set(wanted[:1]))
    finally:
        con.close()
    assert wanted, "the synthetic tree has theorems that others depend on"
    tops = [b[1][0].dom_mass for b in batches]
    assert tops == sorted(tops, reverse=True) and all(len(b[1]) <= 3 for b in batches)
    assert counts[0] == {"choke": len(wanted), "choke_read": 1}  # the root's subtree is everything
    settings = load_settings()
    fc = forecast(settings, RunOptions(phase="wheel", batch_size=3))
    assert fc.lines["R1.triage"].calls == len(batches)
    summary = run(settings, RunOptions(phase="wheel", batch_size=3, concurrency=1), sandbox=runner, log=quiet)
    assert summary.stopped is None and summary.calls == len(batches)
    db = data / "state" / "rehearsal.sqlite"
    assert {r[0] for r in rows(db, "SELECT decl_full_name FROM triage")} >= set(wanted)
    assert run(settings, RunOptions(phase="wheel", batch_size=3), sandbox=runner, log=quiet).calls == 0
    limited = run(settings, RunOptions(phase="wheel", batch_size=3, wheel_limit=2, db=data / "state" / "two.sqlite"),
                  sandbox=runner, log=quiet)
    assert len(rows(data / "state" / "two.sqlite", "SELECT 1 FROM triage")) == 2  # two declarations in all,
    assert 1 <= limited.calls <= 2  # in one batch or in two chapters' batches


# --- the API: ring counts and a declaration's step figure -----------------------------------------------------


@pytest.mark.slow
def test_the_api_serves_ring_counts_and_step_figures(built, tmp_path, monkeypatch):
    index, cone, _ = built
    monkeypatch.setattr(chokepoints, "CHOKEPOINT_MASS", 2)
    con = open_cone(cone, index)
    try:
        choke = [r["full_name"] for r in chokepoints.rows(con)]
    finally:
        con.close()
    art_dir = tmp_path / "artifacts"
    art_dir.mkdir()
    png = make_png(64, 48)
    sha = hashlib.sha256(png).hexdigest()
    (art_dir / f"{sha}.png").write_bytes(png)
    store = ArtifactStore(tmp_path / "state" / "eddie_artifacts.sqlite")
    store.put_triage(choke[0], "read by Ember", source="ember", call_id="c1", response_id="r1")
    store.put_triage(choke[1], "a seed row is not a reading", source="seed")
    fig = store.add_witness(choke[0], kind="plot", artifact_sha256=sha, ext="png", source="ember", status="verified",
                            call_id="c2", response_id="r2", origin="summary:3", title="drawn for a step")
    store.add_review(region="R3.arbiter", verdict="faithful", source="ember", witness_id=fig, decl_full_name=choke[0],
                     reasons=["the caption is right"], call_id="c3", response_id="r3")
    monkeypatch.setenv("EDDIE_INDEX_PATH", str(index))
    monkeypatch.setenv("EDDIE_CONE_PATH", str(cone))
    monkeypatch.setenv("EDDIE_ARTIFACTS_DB", str(store.path))
    monkeypatch.setenv("EDDIE_ARTIFACT_DIR", str(art_dir))
    from eddie.api.app import create_app

    client = TestClient(create_app())
    root = client.get("/api/map/node/0").json()
    assert (root["node"]["choke"], root["node"]["choke_read"]) == (len(choke), 1)  # the verified figure is the same decl
    assert sum(c["choke"] for c in root["children"]) == len(choke)
    idx = sqlite3.connect(index)
    decl_id = idx.execute("SELECT id FROM decls WHERE full_name = ?", (choke[0],)).fetchone()[0]
    idx.close()
    d = client.get(f"/api/decl/{decl_id}").json()
    assert d["witnesses"] == []  # chapter drawers and flagship runs still never see a summary figure
    assert [(f["for_step"], f["r3"]["verdict"], f["title"]) for f in d["step_figures"]] == [(3, "faithful", "drawn for a step")]
    cov = coverage([Link(decl_id, choke[0], ("gate chip",))], index=index, artifacts=store.path)
    assert (cov[0].gloss, cov[0].explained, cov[0].plot, cov[0].step_figure, cov[0].bare) == (True, False, False, True, False)
    assert table(cov)[-1].split()[-6:] == ["1", "1", "0", "0", "1", "0"]
