"""Read-only `GET /api/summary`: the proof in 20 steps, each step one chapter, every step clickable.

The text comes from the newest passing summary in the proof database (Ember first; a gemma4 draft only
in a preview). With none yet, the endpoint still answers: a `$0` outline from the cone's structure, each
step showing its chapter's shown headline, badged as structure so it can never pass for a written summary.
Nothing here can reach a model or the ledger.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter

from eddie import paths
from eddie.decompile.store import (
    MAINLINE_SLUG,
    audit_for,
    example_for,
    latest_summary,
    row_sha,
    summary_audit_for,
    summary_sha,
)
from eddie.decompile.tags import TAG
from eddie.planner import chapters as ch
from eddie.planner.mainline import load_mainline

if TYPE_CHECKING:
    from eddie.api.explorer import ExplorerData

STRUCTURE_BADGE = "Outline from the proof's structure ($0): each step shows its chapter's headline; no summary has been written yet"


def lean_refs(con: sqlite3.Connection, names: set[str]) -> dict[str, dict[str, Any]]:
    """[[lean:Name]] -> what a chip opens (decl id and chapter), for names in the index."""
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(names):
        r = con.execute("SELECT d.id, d.kind, p.flow_ord FROM idx.decls d LEFT JOIN decl_metrics m ON m.decl_id = d.id "
                        "LEFT JOIN pillars p ON p.id = m.pillar_id WHERE d.full_name = ? LIMIT 1", (name,)).fetchone()
        if r is not None:
            out[name] = {"decl_id": r[0], "label": None, "kind": r[1], "chapter": (r[2] + 1) if r[2] is not None else None}
    return out


def _json_file(path: Any) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, ValueError):
        return None


STEP_FIGURE = (
    "SELECT w.*, d.id AS decl_id FROM art.witnesses w JOIN idx.decls d ON d.full_name = w.decl_full_name "
    "JOIN decl_metrics m ON m.decl_id = d.id WHERE w.status = 'verified' AND w.source = 'ember' AND "
    "(w.origin = ? OR (m.pillar_id = ? AND COALESCE(w.origin, '') NOT LIKE 'summary:%')) "
    "ORDER BY (w.origin = ?) DESC, w.id DESC LIMIT 1")


def step_figure(con: sqlite3.Connection, pillar_id: int, step: int) -> dict[str, Any] | None:
    """The figure a step shows: one drawn for it (R1, verified by R2, its caption checked by R3), else the newest
    verified Ember witness of its chapter. Seed witnesses never stand in for Ember ones."""
    from eddie.api.atlas import witness_json

    r = con.execute(STEP_FIGURE, (f"summary:{step}", pillar_id, f"summary:{step}")).fetchone()
    if r is None:
        return None
    out = witness_json(r)
    out["for_step"] = (r["origin"] or "") == f"summary:{step}"
    check = con.execute("SELECT verdict, reasons, source FROM art.reviews WHERE witness_id = ? AND region = 'R3.arbiter' "
                        "ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
    out["r3"] = {"verdict": check["verdict"], "reasons": check["reasons"], "source": check["source"]} if check else None
    return out


def register(router: APIRouter, data: ExplorerData) -> None:
    @router.get("/summary/figures")
    def summary_figures() -> dict[str, Any]:
        """The $0 data of the summary's figures (ζ in polar form, the √x ceiling, the chain length, the remark)."""
        path = paths.landscape_dir() / "summary_figures.json"
        found = data.cached("summary_figures", data._mtime(path), lambda: _json_file(path))
        if found is None:
            return {"available": False, "hint": "figures not built: run `make figures`"}
        return {"available": True, **found}

    @router.get("/summary")
    def summary() -> dict[str, Any]:
        from eddie.api.atlas import proof_json, r3_gate_verdicts, written_by
        from eddie.api.explorer import receipts

        with data.cone_con() as con:
            facts = data.cached("chapter_facts", data._mtime(data.cone), lambda: ch.chapter_facts(con))
            shown = data.shown(con)
            schema = data.proof_schema()
            written = latest_summary(con, "proof") if schema else None
            atlas: dict[str, dict[str, Any]] = {}
            witnessed: dict[int, int] = {}
            if data.has_artifacts():
                atlas = {r["pillar_slug"]: dict(r) for r in con.execute("SELECT * FROM art.chapters")}
                # Ember's verified witnesses only: seed ones are shown in the chapter, labelled, but never counted here
                witnessed = dict(con.execute(
                    "SELECT m.pillar_id, COUNT(*) FROM art.witnesses w JOIN idx.decls d ON d.full_name = w.decl_full_name "
                    "JOIN decl_metrics m ON m.decl_id = d.id WHERE w.status = 'verified' AND w.source = 'ember' AND "
                    "COALESCE(w.origin, '') NOT LIKE 'summary:%' GROUP BY m.pillar_id").fetchall())
            r3 = r3_gate_verdicts(con, data)
            by_chapter = {f["chapter"]: f for f in facts}
            texts = {}
            if written is not None:
                texts = {s["chapter"]: s for s in json.loads(written["steps"])}
            steps = []
            for f in facts:
                proof = shown.get(f["slug"])
                sha = row_sha(proof) if proof else None
                audit = audit_for(con, "proof", sha) if sha else None
                gates = [b["full_name"] for b in f["bottlenecks"][:1]] + [t["full_name"] for t in f["final_theorems"][:2]]
                gate = next(({"decl_id": b["id"], "full_name": b["full_name"], "r3_verdict": r3.get(b["full_name"])}
                             for b in [*f["final_theorems"][:1], *f["bottlenecks"][:1]]), None)
                if gate and gate["r3_verdict"] is None:
                    gate["r3_verdict"] = next((r3[n] for n in gates if n in r3), None)
                atlas_row = atlas.get(f["slug"]) or {}
                headline = (proof or {}).get("headline") or atlas_row.get("headline")
                text = texts.get(f["chapter"])
                uses = text["uses"] if text else [n["chapter"] for n in f["builds_on"]]
                steps.append({
                    "step": f["chapter"], "chapter": f["chapter"], "slug": f["slug"], "title": ch.short_title(f["title"]),
                    "full_title": f["title"], "tier": f["tier"], "act": ch.ACT.get(f["tier"]),
                    "text_md": text["text_md"] if text else None, "headline": headline,
                    "uses": [{"chapter": u, "slug": by_chapter[u]["slug"]} for u in uses if u in by_chapter],
                    "has_proof": proof is not None, "proof_source": proof["source"] if proof else None,
                    "verified_witnesses": witnessed.get(f["pillar_id"], 0),
                    "figure": step_figure(con, f["pillar_id"], f["chapter"]) if data.has_artifacts() else None,
                    "fix_rounds": int(json.loads(proof.get("stats") or "{}").get("fix_round") or
                                      (1 if ":fix:" in (proof.get("step_key") or "") else 0)) if proof else 0,
                    "audit": {"verdict": audit["verdict"], "source": audit["source"]} if audit else None,
                    "has_example": bool(sha and example_for(con, "proof", sha)), "gate": gate,
                })
            out: dict[str, Any] = {"available": True, "chapters": len(facts), "steps": steps}
            if written is None:
                out.update({"source": "structure", "badge": STRUCTURE_BADGE, "title": None, "arc_md": None,
                            "outlook_md": None, "provenance": None})
                names: set[str] = set()
            else:
                inputs = json.loads(written["inputs"] or "[]")
                stale = False
                own = data.shown(con, written["source"])  # a summary is compared with its own source's chapters
                for i in inputs:
                    now = own.get(i["slug"])
                    if i.get("kind") in ("proof", "mainline"):
                        stale |= now is None or row_sha(now) != i.get("sha")
                    else:
                        stale |= now is not None  # a proof chapter now exists where the summary had only a headline
                review = summary_audit_for(con, "proof", summary_sha(written))
                found = receipts(con, [written.get("call_id"), review.get("call_id") if review else None], "proof")
                out.update({"source": written["source"], "badge": None, "title": written["title"], "arc_md": written["arc_md"],
                            "outlook_md": written["outlook_md"],
                            "provenance": {**(written_by(written, found) or {}), "version": written["version"],
                                           "stale": stale, "inputs": inputs,
                                           "fix_rounds": int(json.loads(written.get("stats") or "{}").get("fix_round") or 0)},
                            "review": None if review is None else {
                                "verdict": review["verdict"], "round": review["round"], "notes_md": review["notes_md"],
                                "items": json.loads(review["items"] or "[]"), "written_by": written_by(review, found)}})
                names = set(TAG.findall("\n".join([written["arc_md"], written["outlook_md"],
                                                   *[s["text_md"] or "" for s in steps]])))
            # the main line: its $0 graph (exact reference paths) and, when written, its text with R3's audit
            graph_path = paths.landscape_dir() / "mainline.json"
            graph = data.cached("mainline_graph", data._mtime(graph_path), lambda: load_mainline(graph_path))
            line = shown.get(MAINLINE_SLUG)
            text = None
            if line is not None:
                sha = row_sha(line)
                a = audit_for(con, "proof", sha)
                found = receipts(con, [line.get("call_id"), a.get("call_id") if a else None], "proof")
                text = proof_json(line, audit=a, found=found)
                text["fix_rounds"] = int(json.loads(line.get("stats") or "{}").get("fix_round") or
                                         (1 if ":fix:" in (line.get("step_key") or "") else 0))
                names |= set(TAG.findall(line["proof_md"] or ""))
            out["mainline"] = None if graph is None and text is None else {
                "graph": None if graph is None else {k: graph[k] for k in ("anchors", "nodes", "edges", "branches",
                                                                           "chapters_on_line", "roles")},
                "text": text}
            out["refs"] = lean_refs(con, names)
            return out
