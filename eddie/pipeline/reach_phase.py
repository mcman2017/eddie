"""The `reach-1`, `reach-2`, `reach-3` phases of run-ember: R1 reads the live declarations nearest to Main.

"Nearest" is `decl_metrics.depth`, the number the Inspector shows as "Steps from Main". The pass goes ring by ring:
every unread declaration 3 steps away, then 4, and so on, until its budget is spent. Nothing else runs here: no
figure, no R2, no R3, no chapter.

The queue is frozen. `plan()` writes it once ($0) and every process reads the same file, so a batch is the same
list of declarations, with the same step key, in every process. The ledger says what was paid for, and a process
sends only what the ledger shows unpaid (`state_of`):

* a batch whose step is done is skipped; the ids its reply left out are asked for once more, as `triage_batch`
  itself does;
* a batch never sent is sent, whichever stage first met it. So is one that was sent and never billed (a 429 that
  outlived its retries, no connection), up to `MAX_TRIES` times;
* a batch that was paid for and whose reply was unusable is never sent again. Only its two halves may be, once
  each, as `triage_batch` does in the process that paid;
* a batch that was paid for and not stored (its process died in between) is read back for $0 from the journal by
  the stage that paid. For any other stage, or without a journal entry, it is parked for good: a ledger tag
  carries the paying stage's name, so another stage's call slot would not find the payment and would pay again.

The three names are one pass in three stages, because one phase may never spend more than $2.00
(`RUN_CAP_HARD_CEILING_USD`): each stage has its own budget and needs its own dated session confirmation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eddie.pipeline.calls import make_tag
from eddie.pipeline.select import DeclRef, PillarPlan
from eddie.planner import chokepoints

REACH_PHASES = ("reach-1", "reach-2", "reach-3")
QUEUE_NAME = "reach_queue.json"
QUEUE_VERSION = 1
META_KEY = "reach.queue_sha256"
BATCH_SIZE = 25
MAX_STEPS = 13  # how far out the queue is planned; the budget stops the pass long before the last ring
MAX_TRIES = 3  # how often a batch that was never billed may be sent

CANDIDATES = (
    "SELECT d.id, d.full_name, m.pillar_id, m.dom_mass, m.depth FROM decl_metrics m "
    "JOIN idx.decls d ON d.id = m.decl_id "
    "WHERE m.live = 1 AND m.is_root = 0 AND m.depth BETWEEN 1 AND ? AND d.full_name IS NOT NULL "
    "ORDER BY m.depth, d.id"
)

SENDABLE = ("send", "retry", "read-back")


class QueueError(Exception):
    """The queue file is missing, unreadable or not the one this database started with."""


@dataclass(frozen=True)
class Batch:
    step: int  # steps from Main
    slug: str  # the chapter's slug (part of the step key)
    ids: tuple[int, ...]
    check: str = ""  # `names_check` of its declarations when the queue was written


@dataclass(frozen=True)
class Item:
    """What a worker sends: a queue batch (depth 0), or a follow-up of one (depth 1): half of a batch whose reply
    was unusable, or the ids a reply left out. `triage_batch` never splits a follow-up again."""

    batch: Batch
    ids: tuple[int, ...]
    depth: int = 0
    state: str = "send"  # send | retry | read-back


def queue_path(data_dir: Path) -> Path:
    return Path(data_dir) / "state" / QUEUE_NAME


def names_check(names: list[str]) -> str:
    """The queue holds ids and the store keys a gloss by name: this ties a batch's ids to the names they had when
    the queue was written, so a rebuilt index can never put other declarations behind them."""
    return hashlib.sha256("\n".join(names).encode()).hexdigest()[:12]


def build_queue(con: sqlite3.Connection, read: set[str], *, size: int = BATCH_SIZE,
                max_steps: int = MAX_STEPS) -> list[Batch]:
    """The unread live declarations within `max_steps` of Main, as R1 batches. `con` is the cone with the index
    attached as `idx`. Rings go in step order. Inside a ring a batch holds one chapter's declarations, heaviest
    dominated mass first, and the ring's batches go heaviest first, then in chapter order. A name is planned once
    (the store keys a gloss by name)."""
    from eddie.planner.chapters import chapter_rows

    chapters = {r["pillar_id"]: r for r in chapter_rows(con)}
    size = max(1, size)
    rings: dict[int, dict[int, list[tuple[int, int, str]]]] = {}
    seen = set(read)
    for r in con.execute(CANDIDATES, (max_steps,)):
        if r["full_name"] in seen or r["pillar_id"] not in chapters:
            continue
        seen.add(r["full_name"])
        rings.setdefault(int(r["depth"]), {}).setdefault(int(r["pillar_id"]), []).append(
            (-int(r["dom_mass"] or 0), int(r["id"]), r["full_name"]))
    out: list[Batch] = []
    for step in sorted(rings):
        ring: list[tuple[int, int, int, Batch]] = []
        for pillar_id, members in rings[step].items():
            members.sort()
            row = chapters[pillar_id]
            for i in range(0, len(members), size):
                part = members[i:i + size]
                ring.append((part[0][0], int(row["chapter"]), part[0][1],
                             Batch(step, row["slug"], tuple(m[1] for m in part), names_check([m[2] for m in part]))))
        ring.sort(key=lambda b: b[:3])
        out.extend(b[3] for b in ring)
    return out


def encode(batches: list[Batch], *, size: int, max_steps: int, created_at: float | None = None) -> bytes:
    """The queue file: canonical JSON, so the same queue is the same bytes."""
    rings: dict[str, dict[str, int]] = {}
    for b in batches:
        ring = rings.setdefault(str(b.step), {"declarations": 0, "batches": 0})
        ring["declarations"] += len(b.ids)
        ring["batches"] += 1
    body = {"version": QUEUE_VERSION, "created_at": round(created_at if created_at is not None else time.time(), 3),
            "batch_size": size, "max_steps": max_steps, "rings": rings,
            "batches": [[b.step, b.slug, list(b.ids), b.check] for b in batches]}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode()


def load_queue(path: Path) -> tuple[str, dict[str, Any], list[Batch]]:
    """(sha256 of the file, its header, its batches)."""
    try:
        raw = Path(path).read_bytes()
        body = json.loads(raw)
        if body.get("version") != QUEUE_VERSION:
            raise QueueError(f"{path} is queue version {body.get('version')!r}, not {QUEUE_VERSION}")
        batches = [Batch(int(s), str(slug), tuple(int(i) for i in ids), str(check))
                   for s, slug, ids, check in body["batches"]]
    except FileNotFoundError as exc:
        raise QueueError(f"no reach queue at {path}: run `python -m eddie.cli reach plan` first") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QueueError(f"cannot read the reach queue {path}: {exc}") from exc
    if any(not b.ids or not b.check for b in batches):
        raise QueueError(f"{path} holds a batch with no declarations or no name check")
    header = {k: v for k, v in body.items() if k != "batches"}
    return hashlib.sha256(raw).hexdigest(), header, batches


def reach_steps(db: Path) -> dict[str, sqlite3.Row]:
    """Every step row a reach stage has left in this database, by step key (read-only)."""
    if not Path(db).exists():
        return {}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        marks = ", ".join("?" for _ in REACH_PHASES)
        return {r["step_key"]: r for r in con.execute(
            f"SELECT step_key, phase, kind, status, attempts FROM pipeline_steps WHERE phase IN ({marks})", REACH_PHASES)}
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):  # a schema-1 database has no step queue yet
            return {}
        raise  # anything else must stop the run: an empty answer here would read as "nothing was ever sent"
    finally:
        con.close()


def read_ids(db: Path, source: str) -> set[int]:
    """Declarations that have a gloss from this backend, by id (read-only)."""
    if not Path(db).exists():
        return set()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {int(r[0]) for r in con.execute("SELECT decl_id FROM triage WHERE source = ? AND decl_id IS NOT NULL",
                                               (source,))}
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return set()
        raise
    finally:
        con.close()


def plan(settings: Any, *, size: int = BATCH_SIZE, max_steps: int = MAX_STEPS, replace: bool = False,
         db: Path | None = None) -> dict[str, Any]:
    """Write the queue ($0). What Ember has read comes from the canonical artifacts database. The file is written
    once: after a reach stage has sent anything it is never replaced, because its batches are the step keys."""
    from eddie.pipeline.orchestrator import RunPaths
    from eddie.pipeline.select import open_cone

    paths_ = RunPaths.for_settings(settings, live=True, db=db)
    target = queue_path(settings.data_dir)
    if target.exists():
        if not replace:
            raise QueueError(f"{target} exists: the queue is written once (pass --replace before anything was sent)")
        started = [d for d in (paths_.db, paths_.db.with_name("rehearsal.sqlite")) if reach_steps(d)]
        if started:
            raise QueueError(f"{started[0]} already holds steps of this queue: it cannot be replaced")
    read: set[str] = set()
    if paths_.db.exists():
        art = sqlite3.connect(f"file:{paths_.db}?mode=ro", uri=True)
        try:
            read = chokepoints.ember_read(art, schema="")
        finally:
            art.close()
    con = open_cone(paths_.cone, paths_.index)
    try:
        batches = build_queue(con, read, size=size, max_steps=max_steps)
    finally:
        con.close()
    raw = encode(batches, size=size, max_steps=max_steps)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "wb") as fh:  # the exact bytes: the file's hash is what every run checks
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)
    sha, header, _ = load_queue(target)
    return {"path": str(target), "sha256": sha, "batches": len(batches),
            "declarations": sum(len(b.ids) for b in batches), **header}


def refs_for(con: sqlite3.Connection, batch: Batch) -> list[DeclRef]:
    """A queue batch's declarations, in the batch's own order, checked against the names it was planned with."""
    ids = batch.ids
    marks = ", ".join("?" for _ in ids)
    rows = {int(r["id"]): r for r in con.execute(
        "SELECT d.id, d.full_name, d.kind, m.pillar_id, m.dom_mass, m.score, m.is_root FROM decl_metrics m "
        f"JOIN idx.decls d ON d.id = m.decl_id WHERE d.id IN ({marks})", ids)}
    missing = [i for i in ids if i not in rows]
    if missing:
        raise QueueError(f"the queue names declaration {missing[0]}, which this cone does not have: plan it again")
    refs = [DeclRef(i, rows[i]["full_name"], rows[i]["kind"], rows[i]["pillar_id"], int(rows[i]["dom_mass"] or 0),
                    float(rows[i]["score"] or 0.0), bool(rows[i]["is_root"])) for i in ids]
    if batch.check and names_check([r.full_name for r in refs]) != batch.check:
        raise QueueError(f"the index changed under the queue: declaration {ids[0]} and its batch no longer carry the "
                         "names they were planned with")
    return refs


def plans_by_slug(con: sqlite3.Connection) -> dict[str, PillarPlan]:
    from eddie.planner.chapters import chapter_rows

    return {r["slug"]: PillarPlan(r["pillar_id"], r["slug"], r["title"], r["chapter"], r["tier"]) for r in chapter_rows(con)}


def key_of(slug: str, ids: tuple[int, ...]) -> str:
    """`orchestrator.batch_key`, without loading the declarations."""
    digest = hashlib.sha256(",".join(str(i) for i in ids).encode()).hexdigest()[:10]
    return f"triage:{slug}:{digest}"


def key_for(batch: Batch) -> str:
    return key_of(batch.slug, batch.ids)


class Paid:
    """What the ledger and the journal know about a call slot, whichever stage made the call (read-only). A ledger
    that cannot be read raises: an empty answer would read as "never paid"."""

    def __init__(self, ledger: Path, journal: Path, backend: str) -> None:
        self.ledger, self.journal, self.backend = Path(ledger), Path(journal), backend

    def rows(self, slot_key: str, attempts: int) -> list[sqlite3.Row]:
        tags = [make_tag(phase, slot_key, a) for phase in REACH_PHASES for a in range(attempts)]
        if not tags or not self.ledger.exists():
            return []
        con = sqlite3.connect(f"file:{self.ledger}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            marks = ", ".join("?" for _ in tags)
            return con.execute(f"SELECT id, tag, state, backend FROM calls WHERE tag IN ({marks}) ORDER BY created_at",
                               tags).fetchall()
        finally:
            con.close()

    def journaled(self, call_id: str) -> bool:
        try:
            entry = json.loads((self.journal / f"{call_id}.json").read_text())
        except (FileNotFoundError, ValueError):
            return False
        return isinstance(entry, dict) and isinstance(entry.get("payload"), dict)


def state_of(key: str, steps: dict[str, Any], phase: str | None, paid: Paid) -> str:
    """What a process of `phase` may do with one step (a queue batch or a follow-up):

    done       stored
    send       never sent (a batch refused at a cap stays here)
    retry      sent, never billed
    read-back  paid by this stage and journaled: its call slot reuses the answer for $0
    split      paid, the reply was unusable: only its halves may still be sent
    busy       a call is still in flight in the ledger
    parked     paid and not readable by this stage, or sent MAX_TRIES times unbilled: never sent again

    `phase` None asks for no stage in particular (the status report): read-back then means some stage can."""
    step, slot = steps.get(key), steps.get(f"{key}:call")
    if step is not None and step["status"] == "done":
        return "done"
    tries = int(slot["attempts"]) if slot is not None else 0
    if tries == 0:
        return "send"
    slot_key = f"{key}:call"
    calls = paid.rows(slot_key, tries)
    if any(r["state"] in ("reserved", "dispatched") for r in calls):
        return "busy"
    billed = [r for r in calls if r["state"] in ("settled", "orphan_charged")]
    if not billed:
        return "retry" if tries < MAX_TRIES and slot["status"] != "failed" else "parked"
    if slot["status"] == "failed":
        return "split"
    last = billed[-1]
    stages = REACH_PHASES if phase is None else (phase,)
    mine = any(last["tag"] == make_tag(ph, slot_key, tries - 1) for ph in stages)
    if mine and last["backend"] == paid.backend and paid.journaled(last["id"]):
        return "read-back"
    return "parked"


@dataclass
class Picked:
    todo: list[Item]
    done: int = 0  # queue batches stored
    retry: int = 0  # sent before and never billed: sent again
    recover: int = 0  # paid by this stage, read back from the journal for $0
    follow_ups: int = 0  # halves of an unusable reply, and ids a reply left out
    parked: int = 0  # paid and not stored, or tried MAX_TRIES times: not sent again
    busy: int = 0  # a call still in flight in the ledger
    unread: int = 0  # declarations of batches that are finished or parked, with no reading


def pick(batches: list[Batch], steps: dict[str, Any], phase: str | None, paid: Paid, read: set[int], *,
         limit: int | None = None) -> Picked:
    """What this process may send, in queue order. `limit` is a queue position: only the first `limit` batches
    are looked at. `read` holds the ids that have a gloss."""
    out = Picked(todo=[])

    def unread(ids: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(i for i in ids if i not in read)

    def take(b: Batch, ids: tuple[int, ...], depth: int, state: str) -> None:
        out.todo.append(Item(b, ids, depth, state))
        out.retry += state == "retry"
        out.recover += state == "read-back"
        out.follow_ups += depth

    def follow(b: Batch, ids: tuple[int, ...]) -> None:
        state = state_of(key_of(b.slug, ids), steps, phase, paid)
        if state in SENDABLE:
            take(b, ids, 1, state)
        elif state == "busy":
            out.busy += 1
        else:  # stored (what it left out is not asked for a third time), or paid and unusable
            out.parked += state != "done"
            out.unread += len(unread(ids))

    for b in batches if limit is None else batches[:max(0, limit)]:
        state = state_of(key_for(b), steps, phase, paid)
        if state == "done":
            out.done += 1
            left = unread(b.ids)
            if left and len(left) < len(b.ids):
                follow(b, left)
            else:
                out.unread += len(left)
        elif state in SENDABLE:
            take(b, b.ids, 0, state)
        elif state == "split" and len(b.ids) > 1:
            mid = len(b.ids) // 2
            follow(b, b.ids[:mid])
            follow(b, b.ids[mid:])
        elif state == "busy":
            out.busy += 1
        else:
            out.parked += 1
            out.unread += len(unread(b.ids))
    return out


async def checked_queue(ctx: Any) -> list[Batch]:
    """The queue this database started with. The first run records the file's hash; a different file afterwards
    is refused before any call, because its batches would be other step keys."""
    from eddie.pipeline.orchestrator import StopRun

    try:
        sha, _, batches = load_queue(queue_path(ctx.settings.data_dir))
    except QueueError as exc:
        raise StopRun(str(exc), hard=True) from exc
    known = await ctx.write(lambda: ctx.store.meta(META_KEY))
    if known is None:
        await ctx.write(lambda: ctx.store.set_meta(META_KEY, sha))
    elif known != sha:
        raise StopRun(f"the reach queue changed (sha256 {sha[:12]}…, this database started with {known[:12]}…): "
                      "refusing to send, a different queue would pay for other batches", hard=True)
    return batches


async def reach(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StopRun, ledger_path_for, triage_batch

    batches = await checked_queue(ctx)
    paid = Paid(ledger_path_for(ctx.settings), ctx.paths.journal, ctx.gateway.backend)

    def look() -> Picked:
        return pick(batches, reach_steps(ctx.paths.db), ctx.opts.phase, paid, read_ids(ctx.paths.db, ctx.source),
                    limit=ctx.opts.reach_limit)

    picked = await ctx.write(look)
    workers = max(1, ctx.opts.concurrency)
    ctx.log(f"{ctx.opts.phase}: {len(picked.todo)} batches to send ({sum(len(i.ids) for i in picked.todo)} declarations, "
            f"nearest to Main first, from step {picked.todo[0].batch.step if picked.todo else '-'}), of them "
            f"{picked.follow_ups} follow-ups, {picked.retry} sent before and never billed, {picked.recover} read back "
            f"for $0; {picked.done} done, {picked.parked} parked, {picked.busy} in flight, {picked.unread} declarations "
            f"left unread by finished or parked batches; {workers} in flight")
    con = ctx.cone()
    try:
        plans = plans_by_slug(con)
        todo = iter(picked.todo)

        async def worker() -> None:
            for item in todo:  # one iterator for every worker: the queue's order is the priority
                if ctx.stopping:
                    return
                try:
                    by_id = {d.id: d for d in refs_for(con, item.batch)}
                    await triage_batch(ctx, plans[item.batch.slug], [by_id[i] for i in item.ids], depth=item.depth)
                except StopRun:
                    return
                except Exception as exc:
                    # anything unexpected stops every worker here, so that calls in flight still settle: an
                    # exception that escaped would close the gateway under them and charge their holds as orphans
                    ctx.stop(f"{ctx.opts.phase} stopped on {type(exc).__name__}: {exc}", hard=True, kind="error")
                    return

        await asyncio.gather(*(worker() for _ in range(workers)))
    finally:
        con.close()


def forecast_lines(fc: Any, req: Any, con: sqlite3.Connection, done: set[str], opts: Any, settings: Any) -> None:
    """Every batch the stage could still send, built exactly as the run builds it. The stage's budget stops it
    long before the queue ends; the forecast says what the whole queue would cost."""
    from eddie.pipeline import prompts
    from eddie.pipeline.orchestrator import TRIAGE_MAX, RunPaths, _triage_prompt

    paths_ = RunPaths.for_settings(settings, live=True, db=opts.db)
    _, _, batches = load_queue(queue_path(settings.data_dir))
    paid = Paid(settings.ledger_path, paths_.journal, "ember")
    picked = pick(batches, reach_steps(paths_.db), opts.phase, paid, read_ids(paths_.db, "ember"), limit=opts.reach_limit)
    fc.skipped_done += picked.done
    for item in picked.todo:
        if item.state == "read-back" or key_of(item.batch.slug, item.ids) in done:
            fc.skipped_done += 1
            continue
        by_id = {d.id: d for d in refs_for(con, item.batch)}
        text, _ = _triage_prompt(con, [by_id[i] for i in item.ids])
        fc.add("R1.triage", req("R1.triage", opts.triage_effort, TRIAGE_MAX, prompts.TRIAGE, text, "triage"), TRIAGE_MAX)


def status(settings: Any, *, db: Path | None = None, rehearsal: bool = False) -> dict[str, Any]:
    """Per ring: planned, read, and where its batches stand; per stage: spend from the ledger ($0, read-only).
    The live run's by default; `rehearsal` reads the mock run's database, journal and shadow ledger instead."""
    from eddie.pipeline.orchestrator import RunPaths, phase_spend_nano

    paths_ = RunPaths.for_settings(settings, live=not rehearsal, db=db)
    ledger = settings.shadow_ledger_path if rehearsal else settings.ledger_path
    source = "mock" if rehearsal else "ember"
    sha, header, batches = load_queue(queue_path(settings.data_dir))
    steps = reach_steps(paths_.db)
    read = read_ids(paths_.db, source)
    paid = Paid(ledger, paths_.journal, source)
    rings: dict[int, dict[str, int]] = {}
    for b in batches:
        ring = rings.setdefault(b.step, {"planned": 0, "read": 0, "batches": 0, "done": 0, "queued": 0, "retry": 0,
                                         "parked": 0, "left_out": 0})
        got = sum(1 for i in b.ids if i in read)
        ring["planned"] += len(b.ids)
        ring["read"] += got
        ring["batches"] += 1
        state = state_of(key_for(b), steps, None, paid)
        if state == "done":
            ring["done"] += 1
            ring["left_out"] += len(b.ids) - got
        elif state == "send":
            ring["queued"] += 1
        elif state == "retry":
            ring["retry"] += 1
        else:  # paid and not stored (or in flight): split, read-back, parked, busy
            ring["parked"] += 1
    stages = {ph: phase_spend_nano(ledger, ph) for ph in REACH_PHASES}
    return {"queue_sha256": sha, "header": header, "rings": rings, "stages_nano": stages,
            "planned": sum(r["planned"] for r in rings.values()), "read": sum(r["read"] for r in rings.values())}
