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

from eddie.decompile.store import audit_for, example_for, latest_summary, row_sha
from eddie.decompile.tags import TAG
from eddie.planner import chapters as ch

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


def register(router: APIRouter, data: ExplorerData) -> None:
    @router.get("/summary")
    def summary() -> dict[str, Any]:
        from eddie.api.atlas import r3_gate_verdicts, written_by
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
                witnessed = dict(con.execute(
                    "SELECT m.pillar_id, COUNT(*) FROM art.witnesses w JOIN idx.decls d ON d.full_name = w.decl_full_name "
                    "JOIN decl_metrics m ON m.decl_id = d.id WHERE w.status = 'verified' GROUP BY m.pillar_id").fetchall())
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
                    if i.get("kind") == "proof":
                        stale |= now is None or row_sha(now) != i.get("sha")
                    else:
                        stale |= now is not None  # a proof chapter now exists where the summary had only a headline
                found = receipts(con, [written.get("call_id")], "proof")
                out.update({"source": written["source"], "badge": None, "title": written["title"], "arc_md": written["arc_md"],
                            "outlook_md": written["outlook_md"],
                            "provenance": {**(written_by(written, found) or {}), "version": written["version"],
                                           "stale": stale, "inputs": inputs}})
                names = set(TAG.findall("\n".join([written["arc_md"], written["outlook_md"],
                                                   *[s["text_md"] or "" for s in steps]])))
            out["refs"] = lean_refs(con, names)
            return out
