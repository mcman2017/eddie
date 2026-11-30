"""The `mainline` phase of run-ember: R1 reads and draws for the 20-step summary, R2 looks, R3 checks the maths.

1. R1 reads: triage glosses for the declarations on the main line and within a few dependency steps of it
   (live, nearest first and then most dominant, at most --mainline-triage of them, --mainline-hops steps out),
   chapter by chapter.
2. R1 draws, R2 looks: one figure for every summary step, through the usual witness loop (R1 writes a script,
   the docker sandbox renders it, $0 checks, R2 looks at the PNG, up to four attempts). Each is told what to
   show: a hand-written brief with the exact formulas for the six main-line chapters, else the summary step's
   own words. Its attempts and witness carry the origin `summary:<step>`, so no chapter drawer shows them.
3. R3 checks the maths: every verified figure's caption against its Lean declaration and its brief; the
   verdict is a review row the summary shows beside the figure.

Nothing here writes a chapter or the summary; the decompiler's phases do that.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from collections import deque
from pathlib import Path
from typing import Any

from eddie.decompile.audit import VERDICT, _verdict
from eddie.decompile.checks import BANNED
from eddie.decompile.tags import TAG
from eddie.pipeline.calls import TEXT, text_part
from eddie.pipeline.context import card, neighbours, render
from eddie.pipeline.select import DeclRef, PillarPlan

CAPTION_MARKER = "EDDIE-CAPTION-CHECK"
CAPTION_VERSION = "cc1"
CAPTION_MAX = 16_384
DEFAULT_TRIAGE = 2_000
HOPS = 2

# The six main-line chapters' figures: what to draw, with the exact formulas (the Lean's own objects).
BRIEFS: dict[str, str] = {
    "GlobalTheory.EX.RankVal": (
        "On log-log axes for 10 <= x <= 1e8, shade the band sqrt(x*d1) <= m <= 2*sqrt(x*d1) with d1 = x**(-eps/8) for "
        "eps = 1/53 (the chain length m of RankVal: the number of theta lifts), and draw the line sqrt(x) for comparison; "
        "mark x = 1e6. Title and caption say the chain length grows like x**(1/2 - eps/16)."),
    "Formalism.Gz": (
        "Compute exactly, for integer 2 <= x <= 2000, Sz(x) = sum over n <= x of Lambda(n)*(x/n - 1) (Lambda the von "
        "Mangoldt function) and Gz(x) = Sz(x) - x*log(x) + (1 + gamma)*x with gamma Euler's constant; plot Gz(x) - "
        "log(2*pi) with the curves +/-(2 + gamma - log(4*pi))*sqrt(x). Caption: these are the Lean's Sz and Gz."),
    "Formalism.HC.ChebyshevInequalityOnWindows": (
        "Illustrate the one-sided ceiling Gm(x) <= x**(1/2 + theta) for large x in windows [Y, Y**(3/2)]: plot "
        "|Gz(x) - log(2*pi)| (Gz as Sz(x) - x*log(x) + (1+gamma)*x, Sz(x) = sum of Lambda(n)*(x/n - 1) for n <= x) for "
        "10 <= x <= 1e6 on log-log axes, with the curves x**(1/2 + theta) for theta = 0.02 and 0.05, and shade the "
        "three windows [Y, Y**1.5] for Y = 1e2, 1e3, 1e4. Say in the caption that the Lean's constants are not to scale."),
    "Deduction.zeroFree_of_rpow_window": (
        "Draw the critical strip 0 <= Re(s) <= 1 for |Im(s)| <= 40 with the zeros of zeta (mpmath.zetazero) on Re(s) = "
        "1/2 and their mirror images, and shade the half-planes Re(s) > theta for theta = 0.9, 0.7, 0.55: Landau's step, "
        "a ceiling Gm(y) <= C*y**theta on windows gives no zeros with Re(s) > theta; as theta tends to 1/2 the zero-free "
        "region reaches the critical line."),
    "GlobalTheory.T.thetaChainStep_positive_scalar_standingHypotheses": (
        "Draw the chain of theta lifts U(X0) -> U(X1) -> ... -> U(Xm) as a diagram with matplotlib (no data): m = 8 boxes "
        "in a row joined by arrows, each arrow labelled 'positive scalar', and a note that in the proof the chain has "
        "about sqrt(x) steps. Caption: each step of the chain has a positive scalar under the standing hypotheses."),
    "riemannHypothesis": (
        "Trace zeta(1/2 + i*t) for 0 <= t <= 50 in the complex plane with mpmath.zeta (radius |zeta|, angle arg zeta) on a "
        "polar grid with rings |zeta| = 1, 2, 3, and beside it the trace of zeta(0.6 + i*t): the first passes through 0 "
        "at every zero (t = 14.1347, 21.0220, ...), the second never does in this window. 1x2 panels."),
}
OWN_BRIEF = ("A figure that makes this declaration concrete: a computable special case, a stated analogy, or a diagram "
             "of how its hypotheses feed its conclusion; its title and caption say which.")
GENERIC = ("Draw one figure that makes this step concrete: a computable special case, a stated analogy, or a diagram of "
           "how its hypotheses feed its conclusion. The step says: {text}")

CAPTION_CHECK = f"""{CAPTION_MARKER} {CAPTION_VERSION} · caption check

You check the caption of one figure in a book that explains a formally verified Lean 4 proof. You get the Lean declaration the figure illustrates, what the figure was asked to show, and the figure's title, caption and claimed relation (illustration, analogy or special-case check). Check, item by item:
- every formula, constant and number in the title and caption: is it mathematically right?
- does the caption say what the figure is (an illustration, an analogy, or a check computed over a finite range) without claiming that the figure proves anything?
- where it states the Lean declaration, does it add no hypothesis and drop none?

Output exactly this, with nothing before or after:
VERDICT: faithful | needs_fix
- <one line per point you checked; for needs_fix say exactly what is wrong and what is right instead>

At most 150 words. Never mention the software, any model or company."""


def deep_read_plans(con: sqlite3.Connection, ml: dict[str, Any], *, limit: int, glossed: set[str],
                    hops: int = HOPS) -> list[PillarPlan]:
    """Chapter by chapter, the live declarations on the main line and within `hops` dependency steps of it that have
    no gloss yet, nearest first and then most dominant, at most `limit` in all. `con` is the cone with the index as
    `idx`."""
    from eddie.planner.chapters import chapter_rows

    rows = {r["pillar_id"]: r for r in chapter_rows(con)}
    seen: dict[int, int] = {}
    q = deque((n["id"], 0) for n in ml["nodes"])
    while q:
        d, h = q.popleft()
        if d in seen:
            continue
        seen[d] = h
        if h >= hops:
            continue
        for (dst,) in con.execute("SELECT dst FROM edges WHERE src = ? AND weak = 0", (d,)):
            if dst not in seen:
                q.append((dst, h + 1))
    picks = []
    ids = list(seen)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        for r in con.execute(
                f"SELECT d.id, d.full_name, d.kind, m.pillar_id, m.dom_mass, m.score, m.is_root FROM decl_metrics m "
                f"JOIN idx.decls d ON d.id = m.decl_id WHERE m.decl_id IN ({marks}) AND m.live = 1 AND "
                "d.full_name IS NOT NULL AND d.kind IN ('theorem', 'lemma', 'def', 'abbrev', 'structure', 'class', "
                "'inductive', 'instance')", chunk):
            if r[1] in glossed or r[3] not in rows:
                continue
            picks.append(DeclRef(int(r[0]), r[1], r[2], int(r[3]), int(r[4] or 0), float(r[5] or 0.0), bool(r[6])))
    picks.sort(key=lambda d: (seen[d.id], -d.dom_mass, d.id))  # the line first, then by dominance
    picks = picks[:max(0, limit)]
    plans: dict[int, PillarPlan] = {}
    for d in picks:
        r = rows[d.pillar_id]
        plan = plans.setdefault(d.pillar_id, PillarPlan(d.pillar_id, r["slug"], r["title"], r["chapter"], r["tier"]))
        plan.triage.append(d)
    return sorted(plans.values(), key=lambda p: p.chapter)


def step_targets(con: sqlite3.Connection, ml: dict[str, Any], steps: list[dict[str, Any]],
                 facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """step -> (chapter slug, the declaration its figure illustrates, the brief): a main-line chapter's anchor
    with its hand-written brief, else the first declaration the step cites, else the chapter's chokepoint."""
    by_chapter = {f["chapter"]: f for f in facts}
    text_of = {s["chapter"]: s.get("text_md") or "" for s in steps}
    anchors = {a["name"]: a for a in ml.get("anchors", [])}
    node_ch = {n["name"]: n["chapter"] for n in ml.get("nodes", [])}
    out = []
    for f in facts:
        k = f["chapter"]
        pick = next((name for name in BRIEFS if name in anchors and node_ch.get(name) == k), None)
        brief = BRIEFS.get(pick) if pick else None
        if pick is None:
            tags = TAG.findall(text_of.get(k, ""))
            pick = tags[0] if tags else (f["bottlenecks"][0]["full_name"] if f["bottlenecks"] else None)
            plain = re.sub(r"\[\[lean:([^\]\s]+)\]\]", r"\1", text_of.get(k, "") or f["title"])
            brief = GENERIC.format(text=" ".join(plain.split())[:900])
        if pick is None:
            continue
        r = con.execute("SELECT id FROM idx.decls WHERE full_name = ?", (pick,)).fetchone()
        if r is None:
            continue
        out.append({"step": k, "slug": by_chapter[k]["slug"], "decl_id": int(r[0]), "name": pick, "brief": brief,
                    "mainline": pick in BRIEFS})
    return out


def summary_steps(data_dir: Path) -> list[dict[str, Any]]:
    """The steps of the summary shown (Ember first) in the preview proof database, read-only; [] without one."""
    from eddie.decompile.store import latest_summary

    path = data_dir / "state" / "proof_preview.sqlite"
    if not path.exists():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        s = latest_summary(con, "main", source="ember") or latest_summary(con, "main")
    finally:
        con.close()
    return json.loads(s["steps"]) if s else []


def parse_check(text: str) -> tuple[str | None, list[str], list[str]]:
    raw = (text or "").strip()
    m = VERDICT.search(raw)
    verdict = _verdict(m.group(1)) if m else None
    lines = [ln.strip()[1:].strip() for ln in raw.splitlines() if ln.strip().startswith(("-", "*"))]
    problems = []
    if verdict not in ("faithful", "needs_fix"):
        problems.append("no VERDICT: faithful | needs_fix line")
    if not lines:
        problems.append("no checked points")
    if BANNED.search(raw):
        problems.append("a banned word")
    return verdict, lines, problems


async def caption_check(ctx: Any, wid: int, target: dict[str, Any]) -> None:
    """R3 on one verified summary figure's caption; stored as a review of that witness (region R3.arbiter)."""
    from eddie.pipeline.orchestrator import StepFailed

    key = f"caption:{wid}"
    step = await ctx.write(lambda: ctx.store.ensure_step(phase=ctx.opts.phase, step_key=key, tag=key, kind="caption",
                                                         pillar_slug=target["slug"], decl_full_name=target["name"],
                                                         source=ctx.source))
    if step["status"] == "done":
        return

    def read() -> sqlite3.Row:
        with ctx.store.read() as con:
            return con.execute("SELECT title, caption, relation, decl_full_name, decl_id FROM witnesses WHERE id = ?",
                               (wid,)).fetchone()

    w = await ctx.write(read)
    # The figure is checked against the declaration it was drawn for. The step's target comes from the summary shown
    # now, which may be a later one than the summary the figure was drawn from (the figure is reused by step number).
    decl_id, brief = target["decl_id"], target["brief"]
    if w["decl_full_name"] and w["decl_full_name"] != target["name"]:
        decl_id = w["decl_id"] or decl_id
        brief = BRIEFS.get(w["decl_full_name"]) or OWN_BRIEF
    con = ctx.cone()
    try:
        tc = card(con, decl_id)
    finally:
        con.close()
    text = "\n".join(["Lean declaration the figure illustrates:", render(tc, label="target", with_context=False),
                      f"What the figure was asked to show: {brief}", f"Title: {w['title']}",
                      f"Caption: {w['caption']}", f"Claimed relation: {w['relation']}", "", "Check the caption now."])
    await ctx.activity("R3.arbiter", target["name"], f"checking the caption of step {target['step']}'s figure")
    try:
        res = await ctx.call_slot(f"{key}:call", region="R3.arbiter", effort=ctx.opts.arbiter_effort,
                                  max_output=CAPTION_MAX, instructions=CAPTION_CHECK, parts=[text_part(text)], schema=TEXT,
                                  summary="concise", retries=1)
    except StepFailed as exc:
        error = str(exc)
        await ctx.write(lambda: ctx.store.mark_step(key, "failed", error=error))
        return
    verdict, lines, problems = parse_check(res.text or "")
    if not res.ok or problems or verdict is None:
        why = res.error or "; ".join(problems)
        await ctx.write(lambda: ctx.store.mark_step(key, "failed", error=why))
        return

    def tx() -> None:
        with ctx.store.tx() as c:
            ctx.store.add_review(region="R3.arbiter", verdict=verdict, source=ctx.source, witness_id=wid,
                                 decl_full_name=w["decl_full_name"] or target["name"], reasons=lines, call_id=res.call_id,
                                 response_id=res.response_id, con=c)
            ctx.store.mark_step(key, "done", result={"verdict": verdict}, con=c)

    await ctx.write(tx)


async def summary_figure(ctx: Any, target: dict[str, Any]) -> int | None:
    """The witness loop for one summary step's figure (scoped to it); returns the verified witness, if any."""
    from eddie.pipeline.orchestrator import REPAIR_ATTEMPTS, StepFailed, _gloss
    from eddie.pipeline.witness import WitnessJob, run_witness

    scope = f"summary:{target['step']}"
    key = f"figure:{scope}"
    step = await ctx.write(lambda: ctx.store.ensure_step(phase=ctx.opts.phase, step_key=key, tag=key, kind="witness",
                                                         pillar_slug=target["slug"], decl_full_name=target["name"],
                                                         source=ctx.source))
    if step["status"] == "done":
        return json.loads(step["result"] or "{}").get("verified")
    gloss = ((await _gloss(ctx, target["name"])) or {}).get("gloss")
    con = ctx.cone()
    try:
        job = WitnessJob(key, target["slug"], card(con, target["decl_id"]), gloss, neighbours(con, target["decl_id"]),
                         brief=target["brief"], scope=scope)
    finally:
        con.close()
    await ctx.write(lambda: ctx.store.mark_step(key, "running"))
    try:
        result = await run_witness(ctx, job, extra=REPAIR_ATTEMPTS if target["mainline"] else 1)
    except StepFailed as exc:
        error = str(exc)
        await ctx.write(lambda: ctx.store.mark_step(key, "failed", error=error))
        return None
    await ctx.write(lambda: ctx.store.mark_step(key, "done", result=result))
    return result.get("verified")


async def mainline(ctx: Any) -> None:
    from eddie import paths
    from eddie.pipeline.orchestrator import StopRun, triage_pillar
    from eddie.planner.chapters import chapter_facts
    from eddie.planner.mainline import load_mainline

    ml = await asyncio.to_thread(load_mainline, paths.landscape_dir() / "mainline.json")
    if ml is None:
        raise StopRun("no main line: build it first (make mainline)", hard=True)

    def glossed() -> set[str]:
        with ctx.store.read() as con:
            return {r[0] for r in con.execute("SELECT decl_full_name FROM triage WHERE source = ?", (ctx.source,))}

    done = await ctx.write(glossed)
    con = ctx.cone()
    try:
        plans = deep_read_plans(con, ml, limit=ctx.opts.mainline_triage, glossed=done, hops=ctx.opts.mainline_hops)
        facts = chapter_facts(con)
        targets = step_targets(con, ml, await asyncio.to_thread(summary_steps, ctx.settings.data_dir), facts)
    finally:
        con.close()
    ctx.log(f"mainline: R1 reads {sum(len(p.triage) for p in plans)} declarations in {len(plans)} chapters "
            f"({ctx.opts.mainline_hops} steps out); "
            f"{len(targets)} summary figures ({sum(t['mainline'] for t in targets)} with main-line briefs)")

    async def guarded(coro: Any) -> Any:
        try:
            return await coro
        except StopRun:
            return None  # the flag is set; everything else stops at its next call

    if ctx.opts.mainline_figures:  # the figures first: they are what the summary shows
        verified = await asyncio.gather(*(guarded(summary_figure(ctx, t)) for t in targets))
        if not ctx.stopping:
            await asyncio.gather(*(guarded(caption_check(ctx, wid, t)) for wid, t in zip(verified, targets, strict=True)
                                   if wid))
    if not ctx.stopping:
        await asyncio.gather(*(guarded(triage_pillar(ctx, p)) for p in plans))


def forecast_lines(fc: Any, req: Any, con: sqlite3.Connection, done: set[str], opts: Any, data_dir: Path) -> None:
    """The mainline phase, before any call: the triage batches exactly, every figure's attempts at its caps
    (weighted like the expand phase), and one caption check per figure."""
    from eddie import paths
    from eddie.pipeline import prompts
    from eddie.pipeline.context import CARRY_CODE, CARRY_HISTORY
    from eddie.pipeline.forecast import FILL_WORDS
    from eddie.pipeline.orchestrator import TRIAGE_MAX, _triage_prompt, batch_key
    from eddie.pipeline.witness import CRITIC_MAX, WORKER_MAX, WORKER_MAX_HIGH
    from eddie.planner.chapters import chapter_facts
    from eddie.planner.mainline import load_mainline

    ml = load_mainline(paths.landscape_dir() / "mainline.json")
    if ml is None:
        return
    art = sqlite3.connect(f"file:{opts.db}?mode=ro", uri=True) if opts.db and Path(opts.db).exists() else None
    glossed = {r[0] for r in art.execute("SELECT decl_full_name FROM triage WHERE source = 'ember'")} if art else set()
    drawn: dict[str, int] = {}  # figure step -> its verified witness (a drawn figure still owes its caption check)
    if art:
        for key, result in art.execute("SELECT step_key, result FROM pipeline_steps WHERE step_key LIKE 'figure:summary:%' "
                                       "AND status = 'done'"):
            wid = json.loads(result or "{}").get("verified")
            if wid:
                drawn[key] = int(wid)
        art.close()
    plans = deep_read_plans(con, ml, limit=opts.mainline_triage, glossed=glossed, hops=opts.mainline_hops)
    size = max(1, opts.batch_size)
    for p in plans:
        for i in range(0, len(p.triage), size):
            batch = p.triage[i:i + size]
            if batch_key(p.slug, batch) in done:
                continue
            text, _ = _triage_prompt(con, batch)
            fc.add("R1.triage", req("R1.triage", opts.triage_effort, TRIAGE_MAX, prompts.TRIAGE, text, "triage"), TRIAGE_MAX)
    targets = step_targets(con, ml, summary_steps(data_dir), chapter_facts(con)) if opts.mainline_figures else []
    for t in targets:
        key = f"figure:summary:{t['step']}"
        if key in done:
            wid = drawn.get(key)
            if wid and f"caption:{wid}" not in done:  # drawn, but R3 has not checked its caption yet
                tc = card(con, t["decl_id"])
                check = "\n".join([render(tc, with_context=False), f"brief: {t['brief']}", f"caption: {FILL_WORDS}"])
                fc.add("R3.arbiter", req("R3.arbiter", opts.arbiter_effort, CAPTION_MAX, CAPTION_CHECK, check, TEXT,
                                         summary="concise"), CAPTION_MAX)
            continue
        tc, nbs = card(con, t["decl_id"]), neighbours(con, t["decl_id"])
        base = "\n".join([render(tc, label="target"), f"brief: {t['brief']}", f"gloss: {FILL_WORDS}",
                          *(render(n, with_context=False) for n in nbs)])
        crit = "\n".join([render(tc, with_context=False), f"brief: {t['brief']}", f"caption: {FILL_WORDS}", "qc {}"])
        attempts = [("medium", WORKER_MAX, 1.0), ("medium", WORKER_MAX, 0.6), ("high", WORKER_MAX_HIGH, 0.35)]
        attempts += [("high", WORKER_MAX_HIGH, 0.2)] * (3 if t["mainline"] else 1)
        for n, (effort, cap, weight) in enumerate(attempts):
            text = base if n == 0 else "\n".join([base, prompts.REPAIR, "x" * (CARRY_CODE + CARRY_HISTORY)])
            fc.add("R1.worker", req("R1.worker", effort, cap, prompts.WORKER, text, "worker"), cap, weight=weight)
            fc.add("R2.critic", req("R2.critic", "medium", CRITIC_MAX, prompts.CRITIC, crit, "critic", image=True),
                   CRITIC_MAX, weight=weight)
        check = "\n".join([render(tc, with_context=False), f"brief: {t['brief']}", f"caption: {FILL_WORDS}"])
        fc.add("R3.arbiter", req("R3.arbiter", opts.arbiter_effort, CAPTION_MAX, CAPTION_CHECK, check, TEXT,
                                 summary="concise"), CAPTION_MAX, weight=0.9)
