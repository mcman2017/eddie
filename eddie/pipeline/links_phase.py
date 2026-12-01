"""The `links` phase of run-ember: no link on the "Proof in 20 steps" page opens to a bare signature.

Its targets are exactly the declarations that page makes clickable (`eddie/planner/summary_links.py` reads the
page's own answer). For each one, whatever is still missing:

1. gloss: R1's plain-English reading, in batches by chapter;
2. figure: for a declaration R1 rated drawable (2 or 3 of 3) that has no verified figure yet, the usual
   witness loop (R1 writes a script, the sandbox renders it, R2 looks), at most `--links-figures` in all;
3. audit: R3's audited explanation with its hypotheses, caveats and citations, which the Inspector shows first.

The figure comes before the audit so R3 sees it. Nothing here writes a chapter or the summary.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

from eddie.pipeline.select import DeclRef, PillarPlan
from eddie.planner.summary_links import DRAWABLE, Link, page_links

PRODUCTS = ("gloss", "figure", "audit")
DEFAULT_FIGURES = 15


def load_page(data_dir: Path) -> dict[str, Any]:
    """The summary page's answer, from the preview proof database when there is one (what the next promote
    ships), else the public one. Read-only."""
    from eddie.api.explorer import ExplorerData
    from eddie.api.summary import build_summary

    data = ExplorerData()
    preview = data_dir / "state" / "proof_preview.sqlite"
    if preview.exists():
        data.proof_db = preview
    return build_summary(data)


def link_plans(con: sqlite3.Connection, links: list[Link]) -> tuple[list[PillarPlan], list[Link]]:
    """The links as one plan per chapter (a gloss batch shares its chapter's context), heaviest first, and the
    links no chapter holds. `con` is the cone with the index as `idx`."""
    from eddie.planner.chapters import chapter_rows

    chapters = {r["pillar_id"]: r for r in chapter_rows(con)}
    plans: dict[int, PillarPlan] = {}
    stray: list[Link] = []
    by_id = {x.decl_id: x for x in links}
    ids = list(by_id)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        found = set()
        for r in con.execute(
                f"SELECT d.id, d.full_name, d.kind, m.pillar_id, m.dom_mass, m.score, m.is_root FROM idx.decls d "
                f"LEFT JOIN decl_metrics m ON m.decl_id = d.id WHERE d.id IN ({marks}) AND d.full_name IS NOT NULL", chunk):
            found.add(int(r[0]))
            row = chapters.get(r[3])
            if row is None:
                stray.append(by_id[int(r[0])])
                continue
            plan = plans.setdefault(r[3], PillarPlan(r[3], row["slug"], row["title"], row["chapter"], row["tier"]))
            plan.triage.append(DeclRef(int(r[0]), r[1], r[2], r[3], int(r[4] or 0), float(r[5] or 0.0), bool(r[6])))
        stray += [by_id[i] for i in chunk if i not in found]
    for plan in plans.values():
        plan.triage.sort(key=lambda d: (-d.dom_mass, d.id))
    return sorted(plans.values(), key=lambda p: p.chapter), stray


def _state(con: sqlite3.Connection, source: str) -> dict[str, Any]:
    """What the store already has, for this run's source (`con` is the artifacts database)."""
    return {
        "gloss": {r[0]: r[1] for r in con.execute("SELECT decl_full_name, visualizability FROM triage WHERE source = ?",
                                                    (source,))},
        "explained": {r[0] for r in con.execute("SELECT decl_full_name FROM intuitions WHERE source = ?", (source,))},
        # any verified figure counts: its own, or one drawn for a summary step
        "drawn": {r[0] for r in con.execute("SELECT DISTINCT decl_full_name FROM witnesses WHERE source = ? AND "
                                            "status = 'verified'", (source,))},
        # a declaration the witness loop already worked on is not picked again (it ended verified, or out of attempts)
        "tried": {r[0] for r in con.execute("SELECT DISTINCT decl_full_name FROM pipeline_steps WHERE kind IN "
                                            "('witness', 'repair') AND decl_full_name IS NOT NULL")},
        "figures": int(con.execute("SELECT COUNT(*) FROM pipeline_steps WHERE phase = 'links' AND kind = 'witness'"
                                   ).fetchone()[0]),
    }


def figure_picks(plans: list[PillarPlan], state: dict[str, Any], *, limit: int) -> list[tuple[PillarPlan, DeclRef]]:
    """Declarations to draw: rated drawable, with no verified figure, never tried; most drawable first, then by
    dominated mass. `limit` counts every figure this phase ever started."""
    room = max(0, limit - state["figures"])
    scored = []
    for plan in plans:
        for d in plan.triage:
            viz = state["gloss"].get(d.full_name) or 0
            if viz >= DRAWABLE and d.full_name not in state["drawn"] and d.full_name not in state["tried"]:
                scored.append((viz, d.dom_mass, -d.id, plan, d))
    scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    return [(s[3], s[4]) for s in scored[:room]]


async def links(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StopRun, arbiter, triage_pillar, witness

    products = tuple(ctx.opts.links_products or PRODUCTS)
    page = await asyncio.to_thread(load_page, ctx.settings.data_dir)
    targets = page_links(page)
    con = ctx.cone()
    try:
        plans, stray = link_plans(con, targets)
    finally:
        con.close()
    ctx.log(f"links: {len(targets)} clickable declarations on the summary page, in {len(plans)} chapters"
            + (f"; {len(stray)} outside every chapter are left alone" if stray else "")
            + f"; products {', '.join(products)}")

    def read() -> dict[str, Any]:
        with ctx.store.read() as c:
            return _state(c, ctx.source)

    async def guarded(coro: Any) -> None:
        try:
            await coro
        except StopRun:
            pass  # the flag is set; everything else stops at its next call

    if "gloss" in products:
        for plan in plans:  # in chapter order; triage_pillar skips what is glossed
            if ctx.stopping:
                break
            await guarded(triage_pillar(ctx, plan))
    if "figure" in products and not ctx.stopping:
        for plan, target in figure_picks(plans, await ctx.write(read), limit=ctx.opts.links_figures):
            if ctx.stopping:
                break
            await guarded(witness(ctx, plan, target, calibration_draft=False, extra=1))
    if "audit" in products and not ctx.stopping:
        explained = (await ctx.write(read))["explained"]
        for plan in plans:
            for target in plan.triage:
                if ctx.stopping:
                    break
                if target.full_name not in explained:
                    await guarded(arbiter(ctx, plan, target))


def forecast_lines(fc: Any, req: Any, con: sqlite3.Connection, done: set[str], opts: Any, data_dir: Path) -> None:
    """The phase before any call: the gloss batches exactly, the figures of declarations already known to be
    drawable (those R1 has yet to rate are not known and not priced), and one audit per unexplained link."""
    from eddie.pipeline import prompts
    from eddie.pipeline.context import CARRY_CODE, CARRY_CRITIQUE, card, neighbours, render
    from eddie.pipeline.forecast import EXPECTED_REPAIRS, FILL_WORDS
    from eddie.pipeline.orchestrator import ARBITER_MAX, TRIAGE_MAX, _triage_prompt, batch_key
    from eddie.pipeline.witness import CRITIC_MAX, schedule

    products = tuple(opts.links_products or PRODUCTS)
    plans, _ = link_plans(con, page_links(load_page(data_dir)))
    state: dict[str, Any] = {"gloss": {}, "explained": set(), "drawn": set(), "tried": set(), "figures": 0}
    if opts.db and Path(opts.db).exists():
        art = sqlite3.connect(f"file:{opts.db}?mode=ro", uri=True)
        try:
            state = _state(art, "ember")
        finally:
            art.close()
    size = max(1, opts.batch_size)
    if "gloss" in products:
        for plan in plans:
            todo = [d for d in plan.triage if d.full_name not in state["gloss"]]
            for i in range(0, len(todo), size):
                batch = todo[i:i + size]
                if batch_key(plan.slug, batch) in done:
                    fc.skipped_done += 1
                    continue
                text, _ = _triage_prompt(con, batch)
                fc.add("R1.triage", req("R1.triage", opts.triage_effort, TRIAGE_MAX, prompts.TRIAGE, text, "triage"),
                       TRIAGE_MAX)
    if "figure" in products:
        for _plan, t in figure_picks(plans, state, limit=opts.links_figures):
            tc, nbs = card(con, t.id), neighbours(con, t.id)
            base = "\n".join([render(tc, label="target"), f"gloss: {FILL_WORDS}", *(render(n, with_context=False) for n in nbs)])
            repair = base + "\n" + "x" * (CARRY_CODE + CARRY_CRITIQUE)
            attempts = [(effort, cap, 1.0 if n == 0 else EXPECTED_REPAIRS / 3)
                        for n, (_origin, effort, cap) in enumerate(schedule(False))]
            attempts.append((attempts[-1][0], attempts[-1][1], 0.2))  # the one extra attempt (extra=1)
            crit = "\n".join([render(tc, with_context=False), f"caption: {FILL_WORDS}", "qc {}"])
            for n, (effort, cap, weight) in enumerate(attempts):
                fc.add("R1.worker", req("R1.worker", effort, cap, prompts.WORKER, repair if n else base, "worker"), cap,
                       weight=weight)
                fc.add("R2.critic", req("R2.critic", "medium", CRITIC_MAX, prompts.CRITIC, crit, "critic", image=True),
                       CRITIC_MAX, weight=weight)
    if "audit" in products:
        for plan in plans:
            for t in plan.triage:
                if t.full_name in state["explained"] or f"arbiter:{t.full_name}" in done:
                    continue
                tc, nbs = card(con, t.id), neighbours(con, t.id)
                text = "\n".join([render(tc, label="target"), "x" * 3_000, *(render(n, with_context=False) for n in nbs),
                                  f"gloss: {FILL_WORDS}", f"witness: {FILL_WORDS}"])
                for attempt in range(2):  # one retry is allowed
                    fc.add("R3.arbiter", req("R3.arbiter", opts.arbiter_effort, ARBITER_MAX, prompts.ARBITER, text, "arbiter",
                                             summary="concise"), ARBITER_MAX, weight=1.0 if attempt == 0 else 0.0)
