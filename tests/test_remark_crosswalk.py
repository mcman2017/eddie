"""The remark crosswalk ($0): the remark's milestones checked against live declarations, by chapter."""

from __future__ import annotations

import gzip
import inspect
import re
import sqlite3
from pathlib import Path

import pytest

import eddie.planner.remark_notes as notes
from eddie.decompile.latex import tex_problems
from eddie.ingest.build import build_index
from eddie.ingest.cone import build_cone
from eddie.ingest.synthetic import write_sample_tree
from eddie.pipeline.select import open_cone
from eddie.planner.remark_crosswalk import (
    CrosswalkError,
    build_crosswalk,
    chapter_entry,
    load_crosswalk,
    remark_for_chapter,
    write_crosswalk,
)
from eddie.planner.remark_crosswalk import (
    build_crosswalk as _build,
)
from eddie.planner.remark_notes import Milestone, RemarkAnchor

RH = "riemannHypothesis"
TRACE = "Development.Spectral.Trace.critical_line_of_trace"
BOUND = "Lemmata.Bounds.explicit_bound_contradiction"
# the remark's other pages: people, software and an aside the book never repeats
NOT_IN_THE_BOOK = re.compile(
    r"claude|anthropic|openai|chat\s*gpt|\bgpt\b|\bdario\b|\bmeta\b|250[,.]?000|bhargava|sarnak|radziwi|sohl|"
    r"sumner|leiter|dohan|furman|vinther|tajdini|magdish|paika|kerr|sussman|ba[lł]aban|borger", re.I)


@pytest.fixture(scope="module")
def cone(tmp_path_factory):
    root = tmp_path_factory.mktemp("crosswalk")
    write_sample_tree(root / "tree")
    index = root / "index.sqlite"
    build_index(root / "tree", index, workers=1, log=lambda *_: None)
    con = sqlite3.connect(index)
    names = [r[0] for r in con.execute("SELECT full_name FROM decls WHERE full_name IS NOT NULL")]
    con.close()
    spine = root / "spine.tsv.gz"
    with gzip.open(spine, "wt") as fh:
        fh.writelines(f"{n}\tthm\n" for n in names if not n.startswith("Edge."))
    path = root / "cone.sqlite"
    build_cone(index, path, spine_path=spine, workers=1, log=lambda *_: None)
    return path, index


def _chapter(con: sqlite3.Connection, name: str) -> int:
    r = con.execute("SELECT p.flow_ord FROM idx.decls d JOIN decl_metrics m ON m.decl_id = d.id "
                    "JOIN pillars p ON p.id = m.pillar_id WHERE d.full_name = ?", (name,)).fetchone()
    return int(r[0]) + 1


def _setup(con):
    ms = (Milestone(1, "2026-10-06", "A", "first", "x^2"), Milestone(2, "2026-10-07", "B", "second"),
          Milestone(3, "2026-10-08", "C", "third", absent="No declaration of the archive names it."),
          Milestone(4, "2026-10-09", "D", "fourth", absent="It lies outside the proof cone: unused."))
    anchors = (RemarkAnchor(1, _chapter(con, RH), RH, "exact", "the Riemann hypothesis"),
               RemarkAnchor(2, _chapter(con, TRACE), TRACE, "named", "the trace route"),
               RemarkAnchor(2, _chapter(con, BOUND), BOUND, "related", "a bound"))
    return ms, anchors


def test_the_crosswalk_checks_each_anchor_and_keeps_statuses_by_chapter(cone, tmp_path):
    con = open_cone(*cone)
    try:
        ms, anchors = _setup(con)
        data = build_crosswalk(con, milestones=ms, anchors=anchors, cautions={_chapter(con, RH): ("not a tower",)})
        rh_ch = _chapter(con, RH)
    finally:
        con.close()
    by_n = {m["n"]: m for m in data["milestones"]}
    assert [by_n[n]["status"] for n in (1, 2, 3, 4)] == ["exact", "named", "not named", "outside the cone"]
    assert by_n[2]["anchors"][0]["status"] == "named"  # strongest first
    assert all(a["statement"] and ":=" not in a["statement"] for m in data["milestones"] for a in m["anchors"])
    entry = chapter_entry(data, rh_ch)
    assert entry["cautions"] == ["not a tower"] and entry["milestones"][0]["gist"] == "first"
    assert remark_for_chapter(data, rh_ch)[0]["anchors"][0]["name"] == RH
    path = write_crosswalk(data, tmp_path)
    assert load_crosswalk(path)["sha"] == data["sha"]
    assert chapter_entry(None, 1) is None and remark_for_chapter(None, 1) == []


def test_a_missing_dead_or_misplaced_anchor_stops_the_build(cone):
    con = open_cone(*cone)
    try:
        ms, anchors = _setup(con)

        def build_crosswalk(con, **kw):  # the synthetic cone has fewer chapters than the real cautions name
            return _build(con, cautions={}, **kw)

        with pytest.raises(CrosswalkError, match="not a declaration"):
            build_crosswalk(con, milestones=ms, anchors=(*anchors, RemarkAnchor(1, 1, "No.Such.decl", "named", "x")))
        with pytest.raises(CrosswalkError, match="not live"):
            build_crosswalk(con, milestones=ms, anchors=(*anchors, RemarkAnchor(1, 1, "Edge.char_literal", "named", "x")))
        wrong = _chapter(con, RH) % 20 + 1
        with pytest.raises(CrosswalkError, match="sits in chapter"):
            build_crosswalk(con, milestones=ms, anchors=(*anchors, RemarkAnchor(2, wrong, RH, "named", "x")))
        with pytest.raises(CrosswalkError, match="no anchor"):
            build_crosswalk(con, milestones=(*ms, Milestone(5, "2026-10-10", "E", "fifth")), anchors=anchors)
        with pytest.raises(CrosswalkError, match="listed twice"):
            build_crosswalk(con, milestones=ms, anchors=(*anchors, anchors[0]))
        with pytest.raises(CrosswalkError, match="does not exist"):
            build_crosswalk(con, milestones=ms, anchors=(*anchors, RemarkAnchor(9, 1, RH, "named", "x")))
        with pytest.raises(CrosswalkError, match="caution names chapter"):
            _build(con, milestones=ms, anchors=anchors, cautions={99: ("x",)})
    finally:
        con.close()


def test_the_curated_notes_are_complete_paraphrase_and_render():
    assert [m.n for m in notes.MILESTONES] == list(range(1, 21))
    for m in notes.MILESTONES:
        assert m.title and m.gist and len(m.gist.split()) <= 60
        if m.tex:
            assert tex_problems(m.tex) == [], (m.n, tex_problems(m.tex))
    with_anchor = {a.n for a in notes.ANCHORS}
    assert all(bool(m.absent) != (m.n in with_anchor) for m in notes.MILESTONES)
    assert {a.status for a in notes.ANCHORS} <= {"exact", "named", "related"}
    assert all(1 <= a.chapter <= 20 for a in notes.ANCHORS)
    # milestones 1, 4 and 19 have no live anchor; the book never claims them
    assert {m.n for m in notes.MILESTONES if m.absent} == {1, 4, 19}


def test_nothing_from_the_remarks_other_pages_reaches_the_book():
    text = inspect.getsource(notes)
    assert NOT_IN_THE_BOOK.search(text) is None, NOT_IN_THE_BOOK.search(text)
    assert NOT_IN_THE_BOOK.search(notes.CHAIN_LINE) is None and "√X" in notes.CHAIN_LINE


def test_the_crosswalk_carries_no_statistics_into_a_prompt(tmp_path):
    from eddie.decompile.checks import TELEMETRY

    text = inspect.getsource(notes)
    for rx, what in TELEMETRY:
        assert rx.search(text) is None, what


def test_the_shipped_crosswalk_if_built_matches_the_notes():
    path = Path(__file__).resolve().parents[1] / "data" / "index" / "landscape" / "remark_crosswalk.json"
    data = load_crosswalk(path)
    if data is None:
        pytest.skip("no crosswalk built here (make crosswalk)")
    assert [m["n"] for m in data["milestones"]] == list(range(1, 21))
    assert {m["n"] for m in data["milestones"] if not m["anchors"]} == {1, 4, 19}
    assert not data["chapters"]["7"]["anchors"] and not data["chapters"]["12"]["anchors"]
    assert data["chapters"]["12"]["cautions"]  # the decomposition is not the tower
    assert NOT_IN_THE_BOOK.search(str(data)) is None
