"""Before/after reports for decompiled chapters: `decompile report --db … --chapters … --out …`.

One Markdown file per chapter (`ch{N}_before_after.md`), readable on its own: the chapter as the
site serves it today (the Ember R4 text, read `mode=ro` from the canonical artifacts database), the
decompiled proof that would be shown (its LaTeX renders in any Markdown preview with math, VS Code's
included), the refine pass's review notes, every version with its checks and tokens, the Lean source
it was written from, and the screenshots `verify_strip.mjs --proof-shots` took.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from eddie.decompile.store import recheck


def _ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _before(artifacts_db: Path, slug: str) -> dict[str, Any] | None:
    if not artifacts_db.exists():
        return None
    con = _ro(artifacts_db)
    try:
        row = con.execute("SELECT * FROM chapters WHERE pillar_slug = ?", (slug,)).fetchone()
    finally:
        con.close()
    return dict(row) if row else None


def _versions(db: Path, chapter: int) -> list[dict[str, Any]]:
    con = _ro(db)
    try:
        return [dict(r) for r in con.execute("SELECT * FROM proof_chapters WHERE chapter = ? ORDER BY version", (chapter,))]
    finally:
        con.close()


def _bundle(db: Path, sha: str) -> dict[str, Any]:
    con = _ro(db)
    try:
        row = con.execute("SELECT bundle_json FROM proof_bundles WHERE sha256 = ?", (sha,)).fetchone()
    finally:
        con.close()
    return json.loads(row[0]) if row else {}


def _when(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m-%d %H:%M UTC") if ts else "?"


def chapter_report(db: Path, chapter: int, *, artifacts_db: Path, shots: Path) -> tuple[str, str] | None:
    versions = _versions(db, chapter)
    if not versions:
        return None
    stale = {v["version"]: recheck(v["headline"], v["proof_md"], _bundle(db, v["bundle_sha256"]))
             for v in versions if v["status"] == "passing"}
    stale = {k: p for k, p in stale.items() if p}
    shown = next((v for v in reversed(versions) if v["status"] == "passing" and v["version"] not in stale), None)
    latest = versions[-1]
    pick = shown or latest
    slug, title = pick["pillar_slug"], pick["title"]
    bundle = _bundle(db, pick["bundle_sha256"])
    before = _before(artifacts_db, slug)
    lines = [f"# Chapter {chapter}: {title}, before and after", ""]
    if shown:
        lines.append(f"**Shown:** version {shown['version']} (pass {shown['pass']}), {shown['provider']} model "
                     f"`{shown['model'] or '?'}`, written {_when(shown['created_at'])}. A local preview, not Ember output.")
    else:
        lines.append("**Nothing is shown for this chapter yet:** no version passed every check (see the table).")
    lines += ["", "| version | pass | status | words | formulas | tags | problems | warnings | in tokens | out tokens | seconds |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for v in versions:
        st = json.loads(v["stats"] or "{}")
        status = "passed then, fails today's checks" if v["version"] in stale else v["status"]
        lines.append(f"| {v['version']} | {v['pass']} | {status} | {st.get('words', '')} | {st.get('formulas', '')} | "
                     f"{st.get('tags', '')} | {len(json.loads(v['problems']))} | {len(json.loads(v['warnings']))} | "
                     f"{v['input_tokens'] or ''} | {v['output_tokens'] or ''} | "
                     f"{round(v['latency_ms'] / 1000) if v['latency_ms'] else ''} |")
    for name, label in (("proof", "the proof view"), ("audit", "the Lean audit view")):
        img = shots / f"after-{slug}-{name}.png"
        if img.is_file():
            lines += ["", f"Screenshot of {label}: [{img.name}]({img.name})"]
    img = shots / f"before-{slug}.png"
    if img.is_file():
        lines += ["", f"Screenshot of the chapter as served today: [{img.name}]({img.name})"]

    lines += ["", "---", "", "## After: the decompiled proof", ""]
    if pick is not shown:
        lines += [f"> Version {pick['version']} did not pass the checks; it is reproduced for reading, and is not shown on the site.", ""]
    lines += [f"**{pick['headline'] or '(no headline)'}**", "", pick["proof_md"] or "", ""]
    problems = json.loads(pick["problems"]) + stale.get(pick["version"], [])
    warnings = json.loads(pick["warnings"])
    if problems or warnings:
        lines += ["### Automatic checks on this version", ""]
        lines += [f"- PROBLEM: {p}" for p in problems] + [f"- warning: {w}" for w in warnings] + [""]
    reviews = [v for v in versions if v["review_md"]]
    if reviews:
        r = reviews[-1]
        lines += [f"### The refine pass's review notes (version {r['version']})", "", r["review_md"], ""]

    lines += ["---", "", "## Before: the chapter as the site serves it today", ""]
    if before:
        lines += [f"*Source: {before['source']}. Headline: {before.get('headline') or '(none)'}*", "", before["synthesis_md"] or "", ""]
    else:
        lines += ["*(no stored chapter text)*", ""]

    lines += ["---", "", "## The Lean source the proof was written from", ""]
    if bundle:
        lines.append(f"{len(bundle.get('decls', []))} declarations and {len(bundle.get('mathlib', []))} Mathlib entries, "
                     f"{bundle.get('profile')} profile, bundle `{pick['bundle_sha256'][:12]}`.")
        lines += ["", "| label | declaration | kind | role | chapter | where |", "|---|---|---|---|---|---|"]
        for d in bundle.get("decls", []):
            lines.append(f"| {d['label']} | `{d['name']}` | {d['kind']} | {d['role']} | {d['chapter']} | "
                         f"{d['path']}:{d['lines'][0]}{' (cut)' if d.get('truncated') else ''} |")
        for m in bundle.get("mathlib", []):
            lines.append(f"| {m['label']} | `{m['name']}` | {m['kind']} | Mathlib | | {m['path']}:{m['line']} |")
    return f"ch{chapter}_before_after.md", "\n".join(lines).rstrip() + "\n"


def write_reports(db: Path, chapters: list[int], out: Path, *, artifacts_db: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for ch in chapters:
        made = chapter_report(db, ch, artifacts_db=artifacts_db, shots=out)
        if made is None:
            continue
        name, text = made
        (out / name).write_text(text, encoding="utf-8")
        written.append(out / name)
    return written
