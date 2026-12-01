"""The `wheel` phase of run-ember: R1 reads the chokepoint theorems Ember has not read yet.

A chokepoint theorem (`eddie/planner/chokepoints.py`) is one that a hundred or more declarations depend on.
The dependency wheel's rings show the share of them read per circle, so this phase is what fills a ring.
Batches go in order of dominated mass, highest first, whichever chapter they are in: a session that stops at
its cap has read the theorems that matter most. Nothing else runs here: no figures, no R3, no chapter.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from eddie.pipeline.select import DeclRef, PillarPlan
from eddie.planner import chokepoints


def wheel_batches(con: sqlite3.Connection, read: set[str], *, size: int, limit: int | None = None,
                  mass: int | None = None) -> list[tuple[PillarPlan, list[DeclRef]]]:
    """The unread chokepoint theorems as R1 batches: grouped by chapter (a batch shares its module context),
    ordered by their heaviest declaration. `limit` caps how many declarations are planned in all."""
    from eddie.planner.chapters import chapter_rows

    chapters = {r["pillar_id"]: r for r in chapter_rows(con)}
    out: list[tuple[PillarPlan, list[DeclRef]]] = []
    for pillar_id, info in chokepoints.by_pillar(con, read, mass).items():
        row = chapters.get(pillar_id)
        if row is None:
            continue
        plan = PillarPlan(pillar_id, row["slug"], row["title"], row["chapter"], row["tier"])
        refs = [DeclRef(int(r["id"]), r["full_name"], r["kind"], pillar_id, int(r["dom_mass"] or 0),
                        float(r["score"] or 0.0), bool(r["is_root"])) for r in info["unread"]]
        for i in range(0, len(refs), max(1, size)):
            out.append((plan, refs[i:i + max(1, size)]))
    out.sort(key=lambda b: (-b[1][0].dom_mass, b[0].chapter, b[1][0].id))
    if limit is not None:
        kept, n = [], 0
        for plan, batch in out:
            if n >= limit:
                break
            kept.append((plan, batch[:limit - n]))
            n += len(kept[-1][1])
        out = kept
    return out


async def wheel(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StopRun, triage_batch

    def read() -> set[str]:
        with ctx.store.read() as con:
            return chokepoints.ember_read(con, schema="") if ctx.source == "ember" else {
                r[0] for r in con.execute("SELECT decl_full_name FROM triage WHERE source = ?", (ctx.source,))}

    done = await ctx.write(read)
    con = ctx.cone()
    try:
        batches = wheel_batches(con, done, size=ctx.opts.batch_size, limit=ctx.opts.wheel_limit)
    finally:
        con.close()
    ctx.log(f"wheel: R1 reads {sum(len(b) for _, b in batches)} unread chokepoint theorems (dominated mass >= "
            f"{chokepoints.CHOKEPOINT_MASS}) in {len(batches)} batches, highest mass first")
    for plan, batch in batches:  # in order, one after another: the order is the priority
        if ctx.stopping:
            break
        try:
            await triage_batch(ctx, plan, batch)
        except StopRun:
            break


def forecast_lines(fc: Any, req: Any, con: sqlite3.Connection, done: set[str], opts: Any) -> None:
    """Every batch the phase would still send, built exactly as the run builds it."""
    from pathlib import Path

    from eddie.pipeline import prompts
    from eddie.pipeline.orchestrator import TRIAGE_MAX, _triage_prompt, batch_key

    read: set[str] = set()
    if opts.db and Path(opts.db).exists():
        art = sqlite3.connect(f"file:{opts.db}?mode=ro", uri=True)
        try:
            read = chokepoints.ember_read(art, schema="")
        finally:
            art.close()
    for plan, batch in wheel_batches(con, read, size=opts.batch_size, limit=opts.wheel_limit):
        if batch_key(plan.slug, batch) in done:
            fc.skipped_done += 1
            continue
        text, _ = _triage_prompt(con, batch)
        fc.add("R1.triage", req("R1.triage", opts.triage_effort, TRIAGE_MAX, prompts.TRIAGE, text, "triage"), TRIAGE_MAX)
