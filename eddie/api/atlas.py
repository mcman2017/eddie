"""Read-only atlas API: the chapters of the proof and the precomputed 3D landscape.

Chapter structure comes from the cone (always true, $0); chapter text comes from the
`chapters` table, where `seed-demo` stores stubs and the R4 consolidator will later store
its syntheses. A stub is always returned with its badge so it can never pass for model
output. The landscape is served exactly as `build-landscape` wrote it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from eddie.decompile.store import audit_for, example_for, row_sha
from eddie.planner import chapters as ch
from eddie.planner.remark_crosswalk import remark_for_chapter

if TYPE_CHECKING:
    from eddie.api.explorer import ExplorerData

LANDSCAPE_HINT = "landscape not built: run `uv run python -m eddie.cli build-landscape`"
# figures drawn for the 20-step summary are shown there only (never in a chapter drawer, so #cinema cannot change)
NOT_SUMMARY = "COALESCE(w.origin, '') NOT LIKE 'summary:%'"
LIST_KEYS = ("pillar_id", "slug", "title", "category", "tier", "tier_label", "chapter", "chapters", "modules", "decls", "live",
             "dead", "ref_in", "ref_out", "net", "max_dom_share", "remark_steps", "prev", "next")


def witness_json(w: sqlite3.Row) -> dict[str, Any]:
    """One witness row in the shape both the inspector and the chapter guide read."""
    out = dict(w)
    out["url"] = f"/api/artifacts/{w['artifact_sha256']}.{w['ext']}"
    out["defects"] = json.loads(w["defects"] or "[]")
    out["qc"] = json.loads(w["qc"]) if w["qc"] else None
    out["critic_verdict"] = json.loads(w["critic_verdict"]) if w["critic_verdict"] else None
    return out


_H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)


_STATEMENT_KINDS = ("def", "abbrev", "structure", "class", "inductive", "instance")


def _statement(kind: str | None, text: str) -> str:
    """What a declaration states: a definition's whole text, a theorem's text before `:=`."""
    return text if kind in _STATEMENT_KINDS else text.split(":=", 1)[0].rstrip()


def written_by(row: dict[str, Any] | None, found: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Who wrote a proof-side row, with its ledger ids and receipt (the API never opens the ledger)."""
    if row is None:
        return None
    return {"source": row.get("source"), "model": row.get("model"), "call_id": row.get("call_id"),
            "response_id": row.get("response_id"), "created_at": row.get("created_at"),
            "receipt": found.get(row.get("call_id") or "")}


def proof_json(row: dict[str, Any], *, audit: dict[str, Any] | None = None, example: dict[str, Any] | None = None,
               found: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """A decompiled proof chapter as the chapter guide reads it: the sections, the Lean source it
    was written from (labels, text, decl ids for the inspector), the statements its tags name, its R3
    audit and worked example (for exactly this version), and an honest provenance."""
    found = found or {}
    md = row["proof_md"] or ""
    heads = list(_H2.finditer(md))
    sections = [{"title": h.group(1).strip(), "md": md[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(md)].strip()}
                for i, h in enumerate(heads)]
    bundle = json.loads(row.get("bundle_json") or "{}")
    source = [{k: d.get(k) for k in ("label", "id", "name", "kind", "role", "chapter", "chapter_title", "path", "lines",
                                      "imported", "truncated", "text")} for d in bundle.get("decls", [])]
    mathlib = [{k: m.get(k) for k in ("label", "name", "kind", "path", "line", "doc", "text")} for m in bundle.get("mathlib", [])]
    refs = {d["name"]: {"decl_id": d["id"], "label": d["label"], "chapter": d["chapter"], "kind": d["kind"]} for d in source}
    refs.update({m["name"]: {"decl_id": None, "label": m["label"], "chapter": None, "kind": m["kind"], "mathlib": True}
                 for m in mathlib})
    statements = {d["name"]: _statement(d["kind"], d["text"] or "") for d in source}
    statements.update({m["name"]: _statement(m["kind"], m["text"] or "") for m in mathlib})
    out = {
        "version": row["version"], "pass": row["pass"], "provider": row["provider"], "model": row["model"],
        "created_at": row["created_at"], "headline": row["headline"], "sections": sections, "refs": refs,
        "source": source, "mathlib": mathlib, "mathlib_rev": bundle.get("mathlib_rev"), "statements": statements,
        "stats": json.loads(row.get("stats") or "{}"), "warnings": json.loads(row.get("warnings") or "[]"),
        "written_by": written_by(row, found), "audit": None, "example": None,
    }
    if audit is not None:
        out["audit"] = {"verdict": audit["verdict"], "round": audit["round"], "notes_md": audit["notes_md"],
                        "items": json.loads(audit["items"] or "[]"), "chapter_version": audit["chapter_version"],
                        "written_by": written_by(audit, found)}
    if example is not None:
        out["example"] = {"title": example["title"], "md": example["example_md"],
                          "stats": json.loads(example.get("stats") or "{}"), "written_by": written_by(example, found)}
    return out


def r3_gate_verdicts(con: sqlite3.Connection, data: ExplorerData) -> dict[str, str]:
    """decl full name -> the newest Day-3 R3 verdict on it (the atlas run's audits of gate theorems)."""
    if not data.has_artifacts():
        return {}
    return {r[0]: r[1] for r in con.execute(
        "SELECT decl_full_name, verdict FROM art.reviews WHERE region = 'R3.arbiter' AND decl_full_name IS NOT NULL "
        "ORDER BY id")}


def register(router: APIRouter, data: ExplorerData) -> None:
    def facts(con: sqlite3.Connection) -> list[dict[str, Any]]:
        return data.cached("chapter_facts", data._mtime(data.cone), lambda: ch.chapter_facts(con))

    def texts(con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        if not data.has_artifacts():
            return {}
        return {r["pillar_slug"]: dict(r) for r in con.execute("SELECT * FROM art.chapters")}

    def badge(text: dict[str, Any] | None) -> str | None:
        return ch.STUB_BADGE if text and text["source"] == "seed" else None

    def crosswalk() -> dict[str, Any] | None:
        from eddie import paths
        from eddie.planner.remark_crosswalk import FILENAME, load_crosswalk

        path = paths.landscape_dir() / FILENAME
        return data.cached("remark_crosswalk", data._mtime(path), lambda: load_crosswalk(path))

    @router.get("/chapters")
    def chapters() -> dict[str, Any]:
        cw = crosswalk()
        with data.cone_con() as con:
            rows = facts(con)
            written = texts(con)
            node = {r[0]: r[1] for r in con.execute("SELECT pillar_id, id FROM tree_nodes WHERE kind = 'pillar'")}
            meta = dict(con.execute("SELECT key, value FROM cone_meta WHERE key IN ('flow_forward_pct', 'flow_method')").fetchall())
            shown = data.shown(con)
            extras: dict[str, tuple[str | None, bool]] = {}
            for slug, r in shown.items():
                sha = row_sha(r)
                a = audit_for(con, "proof", sha)
                extras[slug] = (a["verdict"] if a else None, example_for(con, "proof", sha) is not None)
            witnessed: dict[int, int] = {}
            if data.has_artifacts():
                witnessed = dict(con.execute(
                    "SELECT m.pillar_id, COUNT(*) FROM art.witnesses w JOIN idx.decls d ON d.full_name = w.decl_full_name "
                    "JOIN decl_metrics m ON m.decl_id = d.id WHERE w.status = 'verified' AND "
                    f"{NOT_SUMMARY} GROUP BY m.pillar_id").fetchall())
        out = []
        for f in rows:
            text = written.get(f["slug"])
            out.append({**{k: f[k] for k in LIST_KEYS}, "source": text["source"] if text else None, "badge": badge(text),
                        "node_id": node.get(f["pillar_id"]), "verified_witnesses": witnessed.get(f["pillar_id"], 0),
                        "has_proof": f["slug"] in shown,
                        "proof_source": shown[f["slug"]]["source"] if f["slug"] in shown else None,
                        "audit_verdict": extras.get(f["slug"], (None, False))[0],
                        "has_example": extras.get(f["slug"], (None, False))[1],
                        "remark": remark_for_chapter(cw, f["chapter"])})
        return {"chapters": out, "stub_badge": ch.STUB_BADGE,
                "flow": {"forward_pct": float(meta.get("flow_forward_pct") or 0.0), "method": meta.get("flow_method")}}

    @router.get("/chapters/{slug}")
    def chapter(slug: str) -> dict[str, Any]:
        with data.cone_con() as con:
            f = next((x for x in facts(con) if x["slug"] == slug), None)
            if f is None:
                raise HTTPException(404, "no such chapter")
            out: dict[str, Any] = dict(f)
            # the remark's milestones this chapter's Lean carries, verified against live declarations ([] when none)
            out["remark"] = remark_for_chapter(crosswalk(), f["chapter"])
            text = texts(con).get(slug)
            out["source"] = text["source"] if text else None
            out["badge"] = badge(text)
            out["synthesis_md"] = text["synthesis_md"] if text else None
            out["headline"] = text.get("headline") if text else None
            found = data.shown(con).get(slug)
            out["proof"] = None
            if found is not None:
                from eddie.api.explorer import receipts as proof_receipts

                sha = row_sha(found)
                a = audit_for(con, "proof", sha)
                e = example_for(con, "proof", sha)
                calls = [found.get("call_id"), a.get("call_id") if a else None, e.get("call_id") if e else None]
                out["proof"] = proof_json(found, audit=a, example=e, found=proof_receipts(con, calls, "proof"))
            out["receipt"] = None
            out["pipeline"] = None
            row = con.execute("SELECT id FROM tree_nodes WHERE kind = 'pillar' AND pillar_id = ?", (f["pillar_id"],)).fetchone()
            out["node_id"] = row[0] if row else None
            statuses = data.status_by_decl(con)
            for key in ("bottlenecks", "final_theorems"):
                out[key] = [{**b, "status": statuses.get(b["id"], "live")} for b in f[key]]
            out["witnesses"], out["reviews"], out["planned"], out["receipts"] = [], [], None, {}
            if data.has_artifacts():
                out["witnesses"] = [witness_json(w) for w in con.execute(
                    "SELECT w.*, d.id AS decl_id FROM art.witnesses w JOIN idx.decls d ON d.full_name = w.decl_full_name "
                    f"JOIN decl_metrics m ON m.decl_id = d.id WHERE m.pillar_id = ? AND {NOT_SUMMARY} ORDER BY w.id",
                    (f["pillar_id"],))]
                ids = [w["id"] for w in out["witnesses"]]
                if ids:
                    marks = ", ".join("?" for _ in ids)
                    from eddie.api.explorer import review_json

                    out["reviews"] = [review_json(v) for v in con.execute(
                        f"SELECT * FROM art.reviews WHERE witness_id IN ({marks}) ORDER BY id", ids)]
                from eddie.api.explorer import has_table, receipts

                calls = [text.get("call_id") if text else None] + [w.get("call_id") for w in out["witnesses"]]
                calls += [v.get("call_id") for v in out["reviews"]]
                found = receipts(con, calls)
                out["receipts"] = found
                if text and text.get("call_id"):
                    out["receipt"] = found.get(text["call_id"])
                if has_table(con, "art", "pipeline_steps"):
                    steps = con.execute(
                        "SELECT kind, status, error FROM art.pipeline_steps WHERE pillar_slug = ? AND kind <> 'call'", (slug,)
                    ).fetchall()
                    if steps:
                        counts: dict[str, dict[str, int]] = {}
                        for st in steps:
                            counts.setdefault(st["kind"], {}).setdefault(st["status"], 0)
                            counts[st["kind"]][st["status"]] += 1
                        out["pipeline"] = {"steps": counts,
                                           "errors": [st["error"] for st in steps if st["status"] == "failed" and st["error"]][:5]}
                plan = {r[0]: (r[1], r[2]) for r in con.execute(
                    "SELECT tier, COUNT(*), MIN(scheduled_day) FROM art.work_items WHERE pillar_slug = ? GROUP BY tier", (slug,))}
                if plan:
                    out["planned"] = {"milestones": plan.get(3, (0, None))[0], "first_day": plan.get(3, (0, None))[1],
                                      "consolidation_day": plan.get(4, (0, None))[1]}
            return out

    def landscape_payload() -> bytes:
        path = data.landscape / "landscape.json"
        if not path.is_file():
            raise HTTPException(503, LANDSCAPE_HINT)

        def build() -> bytes:
            raw = json.loads(path.read_text())
            raw["stale"] = None
            if data.cone.exists():
                con = sqlite3.connect(f"file:{data.cone}?mode=ro", uri=True)
                try:
                    row = con.execute("SELECT value FROM cone_meta WHERE key = 'built_at'").fetchone()
                finally:
                    con.close()
                raw["stale"] = bool(row) and row[0] != raw.get("build", {}).get("cone_built_at")
            return json.dumps(raw, separators=(",", ":")).encode()

        return data.cached("landscape", data._mtime(path, data.cone), build)

    @router.get("/landscape")
    def landscape() -> Response:
        return Response(landscape_payload(), media_type="application/json", headers={"Cache-Control": "no-cache"})

    @router.get("/landscape/fields")
    def landscape_fields() -> FileResponse:
        path = data.landscape / "fields.f32"
        if not path.is_file():
            raise HTTPException(503, LANDSCAPE_HINT)
        return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-cache"})
