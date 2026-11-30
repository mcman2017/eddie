"""`decompile promote`: build the public proof database a release may ship, from a preview.

Only Ember rows that pass `run-ember audit` go in, and only as statements: the Lean archive is
third-party material that is never redistributed, so every declaration's text becomes the signature
the shipped index already carries (a theorem's statement, a definition's header), the refine pass's
review notes stay home, and any audit, example or summary text that quotes a line of a proof body
verbatim is left out. Receipts are rebuilt from the ledger itself, never copied from the preview.

The chapter versions keep their identity (their bundle sha), so audits, examples and the summary join
them by content as in the preview. A promoted chapter carries the verdict its checks gave on the host
(`checked_verdict`): the API trusts it instead of rechecking against the reduced bundle.

    data/state/proof_preview.sqlite  --promote-->  data/state/proof_public.sqlite  --release-->  the pod
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from eddie.config import Settings
from eddie.decompile.store import (
    ProofStore,
    audit_for,
    example_for,
    latest_summary,
    row_sha,
    shown_versions,
    summary_audit_for,
    summary_sha,
)

PUBLIC_NAME = "proof_public.sqlite"
BODY_LINE = 40  # a line of a proof body this long, found verbatim in a text, keeps that text home
RECEIPTS = """
CREATE TABLE IF NOT EXISTS ember_calls (
    call_id TEXT PRIMARY KEY, step_key TEXT, tag TEXT, backend TEXT NOT NULL, region TEXT NOT NULL, effort TEXT NOT NULL,
    response_id TEXT, status TEXT, input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER,
    reasoning_tokens INTEGER, cost_nano INTEGER NOT NULL DEFAULT 0, shadow_nano INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER, prompt_version TEXT, created_at REAL NOT NULL
);
"""


class PromoteError(RuntimeError):
    pass


def public_path(settings: Settings) -> Path:
    return settings.data_dir / "state" / PUBLIC_NAME


def statement_text(text: str) -> str:
    """What may leave the host of a declaration: its text before `:=` (statement or header, no body)."""
    return (text or "").split(":=", 1)[0].rstrip()


def checks_fingerprint() -> str:
    """The checks a promoted verdict was reached under (the files that decide 'passing')."""
    h = hashlib.sha256()
    here = Path(__file__).parent
    for name in ("checks.py", "parse.py", "latex.py", "tags.py", "prompts.py"):
        h.update((here / name).read_bytes())
    return h.hexdigest()[:16]


def public_bundle(bundle: dict[str, Any], index: sqlite3.Connection | None) -> dict[str, Any]:
    decls = []
    for d in bundle.get("decls", []):
        sig = None
        if index is not None and d.get("id") is not None:
            r = index.execute("SELECT signature FROM decls WHERE id = ?", (d["id"],)).fetchone()
            sig = r[0] if r else None
        decls.append({**d, "text": statement_text(sig or d.get("text") or ""), "truncated": True})
    mathlib = [{**m, "text": statement_text(m.get("text") or "")} for m in bundle.get("mathlib", [])]
    return {**bundle, "decls": decls, "mathlib": mathlib}


BODY_TOKENS = 3  # a proof line is text ("exact foo h1 h2"), not a bare name: citing a name quotes nothing


def body_lines(bundle: dict[str, Any]) -> set[str]:
    """Long lines of proof text in a bundle's bodies (what follows `:=`), for the verbatim scan. A line that is
    only a declaration name (a term-mode proof `:= Name`) is left out: a chapter cites names in its tags."""
    out = set()
    for d in bundle.get("decls", []):
        text = d.get("text") or ""
        if ":=" not in text:
            continue
        for line in text.split(":=", 1)[1].splitlines():
            line = line.strip()
            if len(line) >= BODY_LINE and len(line.split()) >= BODY_TOKENS:
                out.add(line)
    return out


def verbatim(text: str | None, lines: set[str]) -> list[str]:
    t = text or ""
    return [line for line in lines if line in t][:3]


def _ledger_receipt(led: sqlite3.Connection, call_id: str) -> dict[str, Any] | None:
    r = led.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
    if r is None or r["state"] != "settled" or r["billable"] != 1:
        return None
    return {"call_id": r["id"], "step_key": None, "tag": r["tag"], "backend": r["backend"], "region": r["region"],
            "effort": r["effort"], "response_id": r["response_id"], "status": r["status"], "input_tokens": r["input_tokens"],
            "cached_tokens": r["cached_tokens"], "output_tokens": r["output_tokens"], "reasoning_tokens": r["reasoning_tokens"],
            "cost_nano": r["actual_nano"] or 0, "shadow_nano": r["shadow_nano"] or 0, "latency_ms": r["latency_ms"],
            "prompt_version": None, "created_at": r["created_at"]}


def _copy(w: sqlite3.Connection, table: str, row: dict[str, Any], **override: Any) -> None:
    cols = [c[1] for c in w.execute(f"PRAGMA table_info({table})") if c[1] != "id"]
    data = {**{k: row.get(k) for k in cols if k in row}, **override}
    w.execute(f"INSERT INTO {table} ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})", tuple(data.values()))


def promote(settings: Settings, preview: Path, *, out: Path | None = None, log: Any = print,
            allow_stale_summary: bool = False) -> dict[str, Any]:
    from eddie.pipeline.orchestrator import audit

    preview = Path(preview)
    out = Path(out) if out else public_path(settings)
    if not preview.exists():
        raise PromoteError(f"no preview database at {preview}")
    if not settings.ledger_path.exists():
        raise PromoteError("no Ember ledger on this machine: nothing can be shown as Ember")
    problems = audit(settings, db=preview)
    if problems:
        raise PromoteError(f"run-ember audit found {len(problems)} problem(s) in the preview (first: {problems[0]}); "
                           "nothing was promoted")
    src = sqlite3.connect(f"file:{preview}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    led = sqlite3.connect(f"file:{settings.ledger_path}?mode=ro", uri=True)
    led.row_factory = sqlite3.Row
    index = sqlite3.connect(f"file:{settings.index_path}?mode=ro", uri=True) if settings.index_path.exists() else None
    tmp = out.parent / f".{out.name}.{os.getpid()}.tmp"
    info: dict[str, Any] = {"path": str(out), "chapters": 0, "audits": 0, "examples": 0, "summary": None,
                            "summary_audit": None, "mainline": None, "left_out": []}
    try:
        shown = shown_versions(src, "main", source="ember")
        if not shown:
            raise PromoteError("the preview has no shown Ember proof chapter: nothing to promote")
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        ProofStore(tmp)
        w = sqlite3.connect(tmp, isolation_level=None)
        w.executescript(RECEIPTS)
        w.execute("BEGIN IMMEDIATE")
        fp = checks_fingerprint()
        calls: list[str] = []
        promoted: dict[str, str] = {}
        for slug, row in sorted(shown.items()):
            bundle = json.loads(row["bundle_json"])
            lines = body_lines(bundle)
            if verbatim(row["proof_md"], lines) or verbatim(row["headline"], lines):
                info["left_out"].append(f"chapter {row['chapter']}: its text quotes a proof body line")
                continue
            w.execute("INSERT OR IGNORE INTO proof_bundles (sha256, pillar_slug, profile, bundle_json, created_at, "
                      "statements_only) VALUES (?, ?, ?, ?, ?, 1)",
                      (row["bundle_sha256"], slug, bundle.get("profile") or "ember",
                       json.dumps(public_bundle(bundle, index), ensure_ascii=False), time.time()))
            _copy(w, "proof_chapters", row, review_md=None, checked_verdict="passing", checks_fingerprint=fp)
            calls.append(row["call_id"])
            promoted[slug] = row_sha(row)
            if row["chapter"] == 0:
                info["mainline"] = row["version"]
            else:
                info["chapters"] += 1
            sha = promoted[slug]
            for table, finder, field in (("proof_audits", audit_for, "notes_md"), ("proof_examples", example_for, "example_md")):
                found = finder(src, "main", sha, source="ember")
                if found is None:
                    continue
                if verbatim(found[field], lines):
                    info["left_out"].append(f"chapter {row['chapter']}: its {table[6:-1]} quotes a proof body line")
                    continue
                _copy(w, table, found)
                calls.append(found["call_id"])
                info["audits" if table == "proof_audits" else "examples"] += 1
        summ = latest_summary(src, "main", source="ember")
        if summ is not None:
            inputs = json.loads(summ["inputs"] or "[]")
            fresh = all((i.get("kind") not in ("proof", "mainline") or
                         (i.get("source") == "ember" and promoted.get(i["slug"]) == i.get("sha"))) for i in inputs)
            remark = [i for i in inputs if i.get("kind") == "remark"]
            if remark:  # book v3: written from the crosswalk that ships, or stale
                from eddie.decompile.run import remark_file
                from eddie.planner.remark_crosswalk import load_crosswalk

                cw = load_crosswalk(remark_file())
                fresh = fresh and cw is not None and all(i.get("sha") == cw.get("sha") for i in remark)
            text = "\n".join([summ["arc_md"], summ["outlook_md"], summ["steps"], summ.get("horizon_md") or ""])
            if not fresh and not allow_stale_summary:
                raise PromoteError(f"summary version {summ['version']} was written from chapter versions that are not the "
                                   "ones promoted: run the summary product again first (or pass --allow-stale-summary "
                                   "to promote without it)")
            if not fresh:
                info["left_out"].append("the summary: it was written from chapter versions that are not the ones promoted")
            elif any(verbatim(text, body_lines(json.loads(r["bundle_json"]))) for r in shown.values()):
                info["left_out"].append("the summary: it quotes a proof body line")
            else:
                _copy(w, "proof_summaries", summ)
                calls.append(summ["call_id"])
                info["summary"] = summ["version"]
                review = summary_audit_for(src, "main", summary_sha(summ), source="ember")
                if review is not None:
                    _copy(w, "summary_audits", review)
                    calls.append(review["call_id"])
                    info["summary_audit"] = review["verdict"]
        for call_id in dict.fromkeys(c for c in calls if c):
            receipt = _ledger_receipt(led, call_id)
            if receipt is None:
                raise PromoteError(f"call {call_id} is not a settled, billable ledger call")
            w.execute(f"INSERT INTO ember_calls ({', '.join(receipt)}) VALUES ({', '.join('?' for _ in receipt)})",
                      tuple(receipt.values()))
        w.execute("COMMIT")
        w.close()
        problems = validate_public(tmp)
        if problems:
            raise PromoteError(f"the public database failed its own check (first: {problems[0]})")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        src.close()
        led.close()
        if index is not None:
            index.close()
    for line in info["left_out"]:
        log(f"left out: {line}")
    return info


def validate_public(path: Path) -> list[str]:
    """What a shipped proof database must be: Ember rows only, statements only, no review notes, every
    chapter's verdict frozen, every call with a receipt. release.py runs this on every release."""
    problems: list[str] = []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table in ("proof_chapters", "proof_audits", "proof_examples", "proof_summaries", "summary_audits"):
            if table not in tables:
                continue
            bad = con.execute(f"SELECT COUNT(*) FROM {table} WHERE source <> 'ember'").fetchone()[0]
            if bad:
                problems.append(f"{table}: {bad} rows not written by Ember")
            missing = con.execute(f"SELECT COUNT(*) FROM {table} t WHERE NOT EXISTS "
                                  "(SELECT 1 FROM ember_calls e WHERE e.call_id = t.call_id)").fetchone()[0] \
                if "ember_calls" in tables else 1
            if missing:
                problems.append(f"{table}: {missing} rows without a receipt")
        if "proof_chapters" in tables:
            if con.execute("SELECT COUNT(*) FROM proof_chapters WHERE review_md IS NOT NULL").fetchone()[0]:
                problems.append("proof_chapters: review notes are never shipped")
            if con.execute("SELECT COUNT(*) FROM proof_chapters WHERE COALESCE(checked_verdict, '') <> 'passing'").fetchone()[0]:
                problems.append("proof_chapters: a chapter without its frozen verdict")
        if "proof_bundles" in tables:
            for r in con.execute("SELECT sha256, statements_only, bundle_json FROM proof_bundles"):
                if r["statements_only"] != 1:
                    problems.append(f"proof_bundles[{r['sha256'][:12]}]: not marked statements-only")
                    continue
                b = json.loads(r["bundle_json"])
                for d in [*b.get("decls", []), *b.get("mathlib", [])]:
                    if statement_text(d.get("text") or "") != (d.get("text") or ""):
                        problems.append(f"proof_bundles[{r['sha256'][:12]}]: {d.get('name')} carries more than its statement")
                        break
    finally:
        con.close()
    return problems
