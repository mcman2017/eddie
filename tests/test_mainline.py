"""The main line ($0): exact reference paths between hand-named anchors, and the summary's figure data."""

from __future__ import annotations

import gzip
import math
import sqlite3
from pathlib import Path

import mpmath as mp
import pytest

from eddie.ingest.build import build_index
from eddie.ingest.cone import build_cone
from eddie.ingest.synthetic import write_sample_tree
from eddie.pipeline.select import open_cone
from eddie.planner.mainline import (
    Anchor,
    MainlineError,
    build_mainline,
    load_mainline,
    write_mainline,
)
from eddie.planner.summary_figures import (
    ceiling,
    gz_at_integers,
    polar_traces,
    remark_quote,
    von_mangoldt,
)

RH = "riemannHypothesis"
TRACE = "Development.Spectral.Trace.critical_line_of_trace"
BOUND = "Lemmata.Bounds.explicit_bound_contradiction"
ANCHORS = (Anchor(RH, "the Riemann hypothesis", "summit"), Anchor(TRACE, "the trace route", "ceiling"),
           Anchor(BOUND, "the bound", "ceiling"))
LINKS = ((RH, TRACE), (TRACE, BOUND))


@pytest.fixture(scope="module")
def cone(tmp_path_factory):
    root = tmp_path_factory.mktemp("mainline")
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


def test_the_main_line_follows_exact_reference_paths_between_its_anchors(cone, tmp_path):
    con = open_cone(*cone)
    try:
        data = build_mainline(con, anchors=ANCHORS, links=LINKS)
    finally:
        con.close()
    names = {n["id"]: n["name"] for n in data["nodes"]}
    first, second = data["edges"]
    assert (names[first["from"]], names[first["to"]], first["hops"]) == (RH, TRACE, 1)
    assert names[second["from"]] == TRACE and names[second["to"]] == BOUND and second["hops"] == 2
    assert [names[v] for v in second["via"]] == ["Development.Primes.Explicit.no_off_line_zero"]
    assert not first["weak"] and not second["weak"]
    anchors = [n for n in data["nodes"] if n["anchor"]]
    assert {n["name"] for n in anchors} == {RH, TRACE, BOUND} and all(n["chapter"] for n in anchors)
    assert all(str(c) in data["roles"] for c in data["chapters_on_line"])
    assert all("%" not in r for r in data["roles"].values())  # roles carry no statistics
    path = write_mainline(data, tmp_path)
    assert load_mainline(path)["sha"] == data["sha"]


def test_a_missing_or_unused_anchor_stops_the_build(cone):
    con = open_cone(*cone)
    try:
        with pytest.raises(MainlineError, match="not a declaration"):
            build_mainline(con, anchors=(*ANCHORS, Anchor("No.Such.thing", "x", "lifts")), links=LINKS)
        with pytest.raises(MainlineError, match="not an anchor"):
            build_mainline(con, anchors=ANCHORS[:2], links=LINKS)
        with pytest.raises(MainlineError, match="no path"):
            build_mainline(con, anchors=ANCHORS, links=((BOUND, RH),))  # the proof does not run backwards
    finally:
        con.close()


def test_gz_is_the_lean_sum_and_its_envelope_constant_is_two_plus_gamma_minus_log_four_pi():
    lam = von_mangoldt(200)
    assert lam[8] == pytest.approx(math.log(2)) and lam[9] == pytest.approx(math.log(3)) and lam[12] == 0
    gz = gz_at_integers(200)
    gamma = float(mp.euler)
    for x in (2, 17, 64, 199):  # Gz(x) = Σ_{n≤x} Λ(n)(x/n − 1) − x log x + (1+γ)x, term by term
        brute = sum(lam[n] * (x / n - 1) for n in range(1, x + 1)) - x * math.log(x) + (1 + gamma) * x
        assert gz[x] == pytest.approx(brute, abs=1e-9)
    c = ceiling(quick=True)
    assert c["envelope_c"] == pytest.approx(2 + gamma - math.log(4 * math.pi), abs=1e-6)
    assert c["envelope_c"] == pytest.approx(0.046191, abs=1e-6) and c["max_ratio"] < 1
    assert set(c["explicit"]) == {"1", "3", "10"}  # quick: the first ten zeros only


def test_the_polar_trace_passes_through_zero_at_the_zeros_and_misses_it_off_the_line():
    for gamma in (14.134725, 21.022040, 25.010858):
        assert abs(complex(mp.zeta(0.5 + 1j * gamma))) < 1e-5
    p = polar_traces(quick=True)
    half = next(t for t in p["traces"] if t["sigma"] == 0.5)
    closest = min(math.hypot(a, b) for a, b in zip(half["re"], half["im"], strict=True))
    assert closest < 0.1  # the grid passes close to the centre on the line
    off = next(t for t in p["traces"] if t["sigma"] == 0.6)
    assert off["min_abs"] > 0.05  # and stays away from it at σ = 0.6
    assert p["zeros"][:2] == [pytest.approx(14.134725, abs=1e-5), pytest.approx(21.02204, abs=1e-5)]
    assert p["chi4"]["zeros"][0] == pytest.approx(6.020949, abs=1e-4)


def test_the_remark_is_quoted_only_from_the_pinned_pdf(tmp_path):
    assert remark_quote(tmp_path / "missing.pdf") is None
    forged = tmp_path / "remark.pdf"
    forged.write_bytes(b"%PDF-1.4 not the pinned file")
    assert remark_quote(forged) is None


def test_figures_never_need_a_model(monkeypatch):
    import eddie.planner.summary_figures as sf

    assert not any(name in Path(sf.__file__).read_text() for name in ("gateway", "governor", "httpx"))
