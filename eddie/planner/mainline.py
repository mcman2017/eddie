"""The book's main line ($0): the chain of results that carries the proof, from the chain of theta lifts and
its length (about the square root of the sum's length) to the Riemann hypothesis, as exact paths in the
cone's reference graph.

The anchors are named here by hand: they are where the authors' remark and the Lean agree the heart of the
proof lies (the chain length in `RankVal`, the smoothed von Mangoldt sum `Gz`, the one-sided ceiling
`ChebyshevInequalityOnWindows` and its proof, the Landau form, the theta-lift steps, and the junction that
turns them into nonvanishing for every character). Everything else is computed: each link is a shortest
path of references in the cone (strong references first), so every declaration the diagram shows is one
the proof really uses on that link. A missing or dead anchor stops the build.

Output: `data/index/landscape/mainline.json` (shipped with each release, like the rest of the landscape).
Its labels are short plain descriptions of each anchor's Lean statement, written here, not by a model; the
UI says so. Never a count or other graph statistic goes into a model's prompt from here.
"""

from __future__ import annotations

import collections
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from eddie.planner.chapters import ACT, chapter_rows, net_flows, short_title

SCHEMA = "eddie-mainline/1"
MAINLINE_SLUG = "main-line"
STATEMENT_CHARS = 600


class MainlineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Anchor:
    name: str
    label: str  # what the Lean statement says, in a few plain words
    branch: str  # summit | junction | ceiling | lifts
    short: str = ""  # the diagram's chip text (a few words)


ANCHORS: tuple[Anchor, ...] = (
    Anchor("riemannHypothesis", "the Riemann hypothesis", "summit", "Riemann hypothesis"),
    Anchor("rhOfAll", "the Riemann hypothesis from EveryCharacter", "summit", "RH from every χ"),
    Anchor("allChi", "EveryCharacter, as the final file states it", "summit", "allChi"),
    Anchor("UpperTheory.FinalTheorems.everyCharacter", "EveryCharacter: L(s, χ) ≠ 0 for every Dirichlet character χ and Re(s) > 1/2, unless χ = 1 and s = 1",
           "summit", "L(s,χ) ≠ 0 right of ½"),
    Anchor("UpperTheory.Lit.every_character_of_theta_integrals_local_matching",
           "EveryCharacter from agreeing theta integrals, local matching and further inputs", "junction",
           "the branches meet"),
    Anchor("UpperTheory.Top.zeroFreeAll_of_topG", "ZeroFreeAll: no zeros above the level of the ceiling, for every character of the family", "ceiling",
           "no zeros above the ceiling"),
    Anchor("Formalism.HC.zeroFreeOn_of_tiedWin_cyc", "zero-freeness from the ceiling on windows and the Landau form",
           "ceiling", "zero-free on windows"),
    Anchor("UpperTheory.Comparison₂.level_gm_le_on_family_scales", "proves the ceiling for every level", "ceiling", "the ceiling, proved"),
    Anchor("UpperTheory.Comparison₂.formB", "the Landau form for every level: windows with Gm(x) ≤ x^θ give no zeros above θ", "ceiling",
           "Landau form"),
    Anchor("Formalism.HC.ChebyshevInequalityOnWindows",
           "the ceiling: Gm(x) ≤ x^(1/2 + (eD + eL + 7)ε) for large x in the windows", "ceiling",
           "the √x ceiling"),
    Anchor("Deduction.zeroFree_of_rpow_window",
           "Landau's step: Gm(y) ≤ C·y^θ on windows [Y, Y^(1+δ)] for arbitrarily large Y gives no zeros above θ", "ceiling",
           "Landau's step"),
    Anchor("Formalism.MainNotions.ChainTied", "ties the chain's data to the scale x", "ceiling", "chain tied to x"),
    Anchor("Formalism.Gz", "the smoothed von Mangoldt sum: Σ Λ(n)(x/n − 1) − x log x + (1 + γ)x", "ceiling",
           "the prime sum Gz"),
    Anchor("GlobalTheory.EX.RankVal", "the ranks at a scale: the chain length m with √(xδ₁) ≤ m ≤ 2√(xδ₁)", "ceiling",
           "√x theta lifts"),
    Anchor("GlobalTheory.T.thetaLift_scalarIdentity_matching_adjointInjective",
           "the lifts' scalar identity, matching and injective adjoint", "lifts",
           "lifts match"),
    Anchor("GlobalTheory.T.thetaLift_adjoint_scalarFormula_injective", "a theta lift's scalar formula and injective adjoint",
           "lifts", "injective adjoint"),
    Anchor("GlobalTheory.T.thetaChainStep_positive_scalar_standingHypotheses",
           "each step of the theta chain has a positive scalar", "lifts",
           "each θ-lift positive"),
)

# (consumer, provider): the consumer's Lean uses the provider, through the shortest path found
LINKS: tuple[tuple[str, str], ...] = (
    ("riemannHypothesis", "rhOfAll"),
    ("rhOfAll", "allChi"),
    ("allChi", "UpperTheory.FinalTheorems.everyCharacter"),
    ("UpperTheory.FinalTheorems.everyCharacter", "UpperTheory.Lit.every_character_of_theta_integrals_local_matching"),
    ("UpperTheory.Lit.every_character_of_theta_integrals_local_matching", "UpperTheory.Top.zeroFreeAll_of_topG"),
    ("UpperTheory.Top.zeroFreeAll_of_topG", "Formalism.HC.zeroFreeOn_of_tiedWin_cyc"),
    ("UpperTheory.Top.zeroFreeAll_of_topG", "UpperTheory.Comparison₂.level_gm_le_on_family_scales"),
    ("UpperTheory.Top.zeroFreeAll_of_topG", "UpperTheory.Comparison₂.formB"),
    ("UpperTheory.Top.zeroFreeAll_of_topG", "GlobalTheory.EX.RankVal"),
    ("Formalism.HC.zeroFreeOn_of_tiedWin_cyc", "Formalism.HC.ChebyshevInequalityOnWindows"),
    ("UpperTheory.Comparison₂.level_gm_le_on_family_scales", "Formalism.HC.ChebyshevInequalityOnWindows"),
    ("UpperTheory.Comparison₂.level_gm_le_on_family_scales", "Formalism.MainNotions.ChainTied"),
    ("Formalism.MainNotions.ChainTied", "Formalism.Gz"),
    ("UpperTheory.Comparison₂.formB", "Deduction.zeroFree_of_rpow_window"),
    ("UpperTheory.Lit.every_character_of_theta_integrals_local_matching",
     "GlobalTheory.T.thetaLift_scalarIdentity_matching_adjointInjective"),
    ("GlobalTheory.T.thetaLift_scalarIdentity_matching_adjointInjective",
     "GlobalTheory.T.thetaLift_adjoint_scalarFormula_injective"),
    ("GlobalTheory.T.thetaLift_adjoint_scalarFormula_injective",
     "GlobalTheory.T.thetaChainStep_positive_scalar_standingHypotheses"),
)

BRANCH_TITLES = {
    "summit": "From every character to the Riemann hypothesis",
    "junction": "Where the two branches meet",
    "ceiling": "The ceiling: a square-root bound on a smoothed prime sum, and the Landau step",
    "lifts": "The theta lifts: each step of the chain is positive",
}


class _Graph:
    """The cone's references as two CSR adjacency lists (strong only, and all), consumer -> provider."""

    def __init__(self, con: sqlite3.Connection) -> None:
        edges = np.array(con.execute("SELECT src, dst, weak FROM edges").fetchall(), dtype=np.int64)
        if edges.size == 0:
            edges = np.zeros((0, 3), dtype=np.int64)
        n = int(edges[:, :2].max()) + 1 if len(edges) else 1
        self.strong = self._csr(edges[edges[:, 2] == 0], n)
        self.every = self._csr(edges, n)
        self.n = n

    @staticmethod
    def _csr(e: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
        order = np.argsort(e[:, 0], kind="stable")
        e = e[order]
        start = np.searchsorted(e[:, 0], np.arange(n + 1))
        return start, e[:, 1]

    def path(self, a: int, b: int, *, strong: bool) -> list[int] | None:
        start, dst = self.strong if strong else self.every
        prev = {a: -1}
        q = collections.deque([a])
        while q:
            u = q.popleft()
            if u == b:
                break
            if u >= len(start) - 1:
                continue
            for v in dst[start[u]:start[u + 1]]:
                v = int(v)
                if v not in prev:
                    prev[v] = u
                    q.append(v)
        if b not in prev:
            return None
        out = [b]
        while prev[out[-1]] != -1:
            out.append(prev[out[-1]])
        return out[::-1]


def build_mainline(con: sqlite3.Connection, *, anchors: tuple[Anchor, ...] = ANCHORS,
                   links: tuple[tuple[str, str], ...] = LINKS) -> dict[str, Any]:
    """`con` is the cone database with the index attached as `idx` (see `pipeline.select.open_cone`)."""
    chapters = {r["pillar_id"]: r for r in chapter_rows(con)}
    by_name = {a.name: a for a in anchors}
    for c, p in links:
        for n in (c, p):
            if n not in by_name:
                raise MainlineError(f"link {c} -> {p} names {n}, which is not an anchor")
    ids: dict[str, int] = {}
    for a in anchors:
        r = con.execute("SELECT d.id, COALESCE(m.live, 0) FROM idx.decls d LEFT JOIN decl_metrics m ON m.decl_id = d.id "
                        "WHERE d.full_name = ? ORDER BY m.live DESC LIMIT 1", (a.name,)).fetchone()
        if r is None:
            raise MainlineError(f"anchor {a.name} is not a declaration of the archive")
        if not r[1]:
            raise MainlineError(f"anchor {a.name} is not live: the proof does not use it")
        ids[a.name] = int(r[0])
    graph = _Graph(con)
    nodes: dict[int, dict[str, Any]] = {}

    def node(decl_id: int, anchor: Anchor | None) -> dict[str, Any]:
        if decl_id in nodes:
            return nodes[decl_id]
        r = con.execute("SELECT d.full_name, d.kind, d.signature, m.pillar_id FROM idx.decls d LEFT JOIN decl_metrics m "
                        "ON m.decl_id = d.id WHERE d.id = ?", (decl_id,)).fetchone()
        ch = chapters.get(r["pillar_id"]) if r["pillar_id"] is not None else None
        statement = (r["signature"] or r["full_name"]).strip()
        if len(statement) > STATEMENT_CHARS:
            statement = statement[:STATEMENT_CHARS].rstrip() + " …"
        nodes[decl_id] = {
            "id": decl_id, "name": r["full_name"], "kind": r["kind"], "anchor": anchor is not None,
            "label": anchor.label if anchor else None, "branch": anchor.branch if anchor else None,
            "short": (anchor.short or anchor.label) if anchor else None,
            "chapter": ch["chapter"] if ch else None, "slug": ch["slug"] if ch else None,
            "chapter_title": short_title(ch["title"]) if ch else None, "act": ACT.get(ch["tier"]) if ch else None,
            "tier": ch["tier"] if ch else None, "statement": statement,
        }
        return nodes[decl_id]

    for a in anchors:
        node(ids[a.name], a)
    edges = []
    for consumer, provider in links:
        a, b = ids[consumer], ids[provider]
        path = graph.path(a, b, strong=True)
        weak = False
        if path is None:
            path = graph.path(a, b, strong=False)
            weak = True
        if path is None:
            raise MainlineError(f"no path of references from {consumer} to {provider}")
        via = path[1:-1]
        for v in via:
            node(v, None)
        edges.append({"from": a, "to": b, "hops": len(path) - 1, "via": via, "weak": weak})
    on_line: dict[int, list[str]] = collections.defaultdict(list)
    for a in anchors:
        n = nodes[ids[a.name]]
        if n["chapter"] is not None:
            on_line[n["chapter"]].append(a.name)
    roles = _roles(con, chapters, on_line, {a.name: a for a in anchors})
    data = {
        "schema": SCHEMA,
        "slug": MAINLINE_SLUG,
        "branches": BRANCH_TITLES,
        "anchors": [{"name": a.name, "id": ids[a.name], "label": a.label, "branch": a.branch, "short": a.short or a.label}
                    for a in anchors],
        "nodes": sorted(nodes.values(), key=lambda x: (x["chapter"] or 99, x["id"])),
        "edges": edges,
        "chapters_on_line": sorted(on_line),
        "roles": roles,
    }
    data["sha"] = hashlib.sha256(json.dumps({k: v for k, v in data.items() if k != "sha"}, sort_keys=True,
                                            ensure_ascii=False).encode()).hexdigest()
    return data


def _roles(con: sqlite3.Connection, chapters: dict[int, dict[str, Any]], on_line: dict[int, list[str]],
           anchors: dict[str, Anchor]) -> dict[str, str]:
    """chapter number -> one plain sentence on the chapter's place on the main line (no statistics)."""
    by_chapter = {c["chapter"]: c for c in chapters.values()}
    feeds: dict[int, list[int]] = collections.defaultdict(list)
    for f in net_flows(con):  # strongest flows first
        p, q = chapters.get(f["provider"]), chapters.get(f["consumer"])
        if p is not None and q is not None:
            feeds[p["chapter"]].append(q["chapter"])
    out: dict[str, str] = {}
    for n in sorted(by_chapter):
        names = on_line.get(n)
        if names:
            parts = [f"{name} ({anchors[name].label})" for name in names]
            out[str(n)] = f"Chapter {n} is on the main line: it holds " + "; ".join(parts) + "."
            continue
        # the nearest main-line chapter its results flow into, strongest flow first (breadth-first)
        seen, q, hit = {n}, collections.deque([n]), None
        while q and hit is None:
            u = q.popleft()
            for v in feeds.get(u, []):
                if v in seen:
                    continue
                if v in on_line:
                    hit = v
                    break
                seen.add(v)
                q.append(v)
        if hit is not None:
            out[str(n)] = (f"Chapter {n} is not on the main line; its results reach it through Chapter {hit} "
                           f"({short_title(by_chapter[hit]['title'])}).")
        else:
            out[str(n)] = f"Chapter {n} is not on the main line."
    return out


def write_mainline(data: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "mainline.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def load_mainline(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data.get("schema") == SCHEMA else None
