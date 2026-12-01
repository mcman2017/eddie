"""Before/after reports for decompiled chapters: `decompile report --db … --chapters … --out …`.

One Markdown file per chapter (`ch{N}_report.md`), readable on its own: the proof chapter that is shown
(Ember first, as in the UI; its LaTeX renders in any Markdown preview with math), R3's audit and the
worked example of exactly that version, the $0 gemma4 draft for comparison, every version with its
checks, tokens and cost, the chapter as the site serves it today (read `mode=ro` from the canonical
artifacts database), the Lean source, and the screenshots `verify_strip.mjs --proof-shots` took.
Also `summary.md` (the shown summary in full) and `spend.md` (each product's cost, from the ledger).
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from eddie.decompile.store import (
    audit_for,
    example_for,
    latest_passing,
    latest_summary,
    passes_today,
    recheck,
    row_sha,
)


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


def _who(v: dict[str, Any], region: str = "R4") -> str:
    src = v.get("source") or ("gemma4" if v.get("provider") == "local" else v.get("provider"))
    if src == "ember":
        cost = (v.get("cost_nano") or 0) / 1e9
        return (f"written by Ember (muse-ember-1.0, {region}) for ${cost:.6f}, {v.get('input_tokens') or '?'} in / "
                f"{v.get('output_tokens') or '?'} out tokens, response `{v.get('response_id')}`")
    if src == "gemma4":
        return f"a $0 gemma4 draft (`{v.get('model') or 'gemma4'}`), not Ember"
    return "mock rehearsal text, not written by a model"


def chapter_report(db: Path, chapter: int, *, artifacts_db: Path, shots: Path) -> tuple[str, str] | None:
    versions = _versions(db, chapter)
    if not versions:
        return None
    slug, title = versions[-1]["pillar_slug"], versions[-1]["title"]
    con = _ro(db)
    try:
        shown = latest_passing(con, slug)  # what the UI shows: Ember first, then gemma4
        draft = latest_passing(con, slug, source="gemma4")
        sha = row_sha(shown) if shown else None
        audit = audit_for(con, "main", sha) if sha else None
        example = example_for(con, "main", sha) if sha else None
    finally:
        con.close()
    passing = {v["version"] for v in versions if v["status"] == "passing"}
    stale = {v["version"] for v in versions if v["version"] in passing and (not shown or v["version"] != shown["version"])
             and recheck(v["headline"], v["proof_md"], _bundle(db, v["bundle_sha256"]))}
    revived = {v["version"] for v in versions if v["status"] == "failed" and passes_today(
        v["status"], json.loads(v["problems"]), v["headline"], v["proof_md"], _bundle(db, v["bundle_sha256"]))}
    pick = shown or versions[-1]
    bundle = _bundle(db, pick["bundle_sha256"])
    before = _before(artifacts_db, slug)
    lines = [f"# Chapter {chapter}: {title}", ""]
    if shown:
        lines.append(f"**Shown:** version {shown['version']} (pass {shown['pass']}), {_who(shown)}, {_when(shown['created_at'])}.")
    else:
        lines.append("**Nothing is shown for this chapter yet:** no version passed every check (see the table).")
    if audit:
        lines.append(f"**R3's audit of this version:** {audit['verdict']}" + (" (after one fix round)" if audit["round"] == 2 else "")
                     + f", {_who(audit, 'R3')}.")
    if example:
        lines.append(f"**Worked example:** {example['title']}, {_who(example)}.")
    lines += ["", "| version | pass | source | status | words | formulas | tags | problems | warnings | in tokens | out tokens | cost |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for v in versions:
        st = json.loads(v["stats"] or "{}")
        status = ("passed then, fails today's checks" if v["version"] in stale
                  else "failed then, passes today's checks" if v["version"] in revived else v["status"])
        if shown and v["version"] == shown["version"]:
            status += " (shown)"
        lines.append(f"| {v['version']} | {v['pass']} | {v.get('source') or v['provider']} | {status} | {st.get('words', '')} | "
                     f"{st.get('formulas', '')} | {st.get('tags', '')} | {len(json.loads(v['problems']))} | "
                     f"{len(json.loads(v['warnings']))} | {v['input_tokens'] or ''} | {v['output_tokens'] or ''} | "
                     f"{'$%.6f' % ((v.get('cost_nano') or 0) / 1e9) if (v.get('cost_nano') or 0) else '$0'} |")
    for name, label in (("proof", "the proof view"), ("human", "the human proof"), ("audit", "the Lean audit view")):
        img = shots / f"after-{slug}-{name}.png"
        if img.is_file():
            lines += ["", f"Screenshot of {label}: [{img.name}]({img.name})"]

    lines += ["", "---", "", "## The proof chapter", ""]
    if pick is not shown:
        lines += [f"> Version {pick['version']} did not pass the checks; it is reproduced for reading, and is not shown.", ""]
    lines += [f"**{pick['headline'] or '(no headline)'}**", "", pick["proof_md"] or "", ""]
    problems = json.loads(pick["problems"])
    warnings = json.loads(pick["warnings"])
    if problems or warnings:
        lines += ["### Automatic checks on this version", ""]
        lines += [f"- PROBLEM: {p}" for p in problems] + [f"- warning: {w}" for w in warnings] + [""]
    reviews = [v for v in versions if v["review_md"] and v.get("source") == pick.get("source")]
    if reviews:
        r = reviews[-1]
        lines += [f"### The refine pass's review notes (version {r['version']})", "", r["review_md"], ""]
    if audit:
        lines += [f"## R3's rigor audit: {audit['verdict']}", "", audit["notes_md"] or "", ""]
    if example:
        lines += [f"## Worked example: {example['title']}", "", example["example_md"] or "", ""]
    if shown and draft and draft["version"] != shown["version"]:
        lines += ["---", "", f"## For comparison: the $0 gemma4 draft (version {draft['version']})", "",
                  f"**{draft['headline'] or '(no headline)'}**", "", draft["proof_md"] or "", ""]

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
    return f"ch{chapter}_report.md", "\n".join(lines).rstrip() + "\n"


def summary_report(db: Path) -> str | None:
    """The summary that is shown (Ember first), in full, with the gemma4 draft's for comparison."""
    con = _ro(db)
    try:
        shown = latest_summary(con)
        draft = latest_summary(con, source="gemma4")
    finally:
        con.close()
    if shown is None:
        return None
    v3 = bool(shown.get("horizon_md")) or shown.get("prompt_version") == "su2"
    lines = [f"# {shown['title'] or 'The proof in 20 steps'}", "", f"*Version {shown['version']}, {_who(shown)}.*", "",
             "## How the proof works" if v3 else "## The arc", "", shown["arc_md"], ""]
    for st in json.loads(shown["steps"]):
        uses = ", ".join(f"Chapter {u}" for u in st["uses"]) or "none"
        lines += [f"## Step {st['step']} · Chapter {st['chapter']}: {st['title']}", ""]
        if st.get("intuition_md"):
            lines += [f"*Intuition:* {st['intuition_md']}", ""]
        if st.get("key_tex"):
            lines += ["$$", st["key_tex"], "$$", "", f"*Key formula: `{st.get('key_ref') or '(untagged)'}`*", ""]
        lines += [st["text_md"], "", f"*Uses: {uses}*", ""]
        if "hands" in st:  # book v4
            lines += [f"*Hands to: {', '.join(f'Chapter {u}' for u in st['hands']) or 'none'}*", ""]
    if v3:
        lines += ["## What the archive formalizes along the way", "", shown.get("horizon_md") or "", ""]
    lines += ["## Where the reduction leads", "", shown["outlook_md"], ""]
    inputs = json.loads(shown["inputs"] or "[]")
    lines += ["---", "", "Written from: " + ", ".join(f"ch {i['chapter']} " + (f"v{i.get('version')} ({i.get('source')})"
                                                                         if i.get("kind") == "proof" else f"({i.get('kind')})")
                                               for i in inputs), ""]
    if draft and draft["id"] != shown["id"]:
        lines += ["---", "", f"## For comparison: the $0 gemma4 summary (version {draft['version']})", "", draft["arc_md"], ""]
    return "\n".join(lines).rstrip() + "\n"


def spend_report(db: Path, ledger: Path, phase: str = "decompile") -> str:
    """What every product of one budget phase cost, from the ledger itself: each call's tag is one of the run's own
    call slots (d3:<phase>:<slot hash>:a<attempt>)."""
    from eddie.pipeline.calls import step_hash

    con = _ro(db)
    try:
        slots = [r["step_key"] for r in con.execute("SELECT step_key FROM pipeline_steps WHERE kind = 'call' AND phase = ?",
                                                    (phase,))]
    finally:
        con.close()
    product = {}
    for key in slots:
        kind = {"dc": "chapters", "au": "audit", "ex": "examples", "su": "summary", "sa": "summary audit"}.get(
            key.split(":", 1)[0], "other")
        if ":fix:" in key:
            kind = "fix round"
        product[f"d3:{phase}:{step_hash(key)}:a"] = kind
    led = _ro(ledger)
    try:
        rows = [dict(r) for r in led.execute("SELECT * FROM calls WHERE tag LIKE ? AND billable = 1", (f"d3:{phase}:%",))]
    finally:
        led.close()
    sums: dict[str, list[int]] = {}
    for r in rows:
        kind = product.get(r["tag"].rsplit(":a", 1)[0] + ":a", "other")
        s = sums.setdefault(kind, [0, 0, 0, 0])
        s[0] += 1
        s[1] += r["actual_nano"] or 0
        s[2] += r["input_tokens"] or 0
        s[3] += r["output_tokens"] or 0
    lines = ["| product | calls | cost | input tokens | output tokens |", "|---|---|---|---|---|"]
    for kind in ("chapters", "audit", "fix round", "examples", "summary", "summary audit", "other"):
        if kind in sums:
            n, cost, i, o = sums[kind]
            lines.append(f"| {kind} | {n} | ${cost / 1e9:.6f} | {i:,} | {o:,} |")
    total = [sum(v[k] for v in sums.values()) for k in range(4)]
    lines.append(f"| **total** | {total[0]} | **${total[1] / 1e9:.6f}** | {total[2]:,} | {total[3]:,} |")
    states = {}
    for r in rows:
        states[r["state"]] = states.get(r["state"], 0) + 1
    lines += ["", "Ledger states of these calls: " + ", ".join(f"{k} {v}" for k, v in sorted(states.items()))]
    return "\n".join(lines) + "\n"


def write_reports(db: Path, chapters: list[int], out: Path, *, artifacts_db: Path, ledger: Path | None = None,
                  phase: str = "decompile") -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for ch in chapters:
        made = chapter_report(db, ch, artifacts_db=artifacts_db, shots=out)
        if made is None:
            continue
        name, text = made
        (out / name).write_text(text, encoding="utf-8")
        written.append(out / name)
    summary = summary_report(db)
    if summary:
        (out / "summary.md").write_text(summary, encoding="utf-8")
        written.append(out / "summary.md")
    if ledger is not None and ledger.exists():
        (out / "spend.md").write_text(spend_report(db, ledger, phase), encoding="utf-8")
        written.append(out / "spend.md")
    return written
