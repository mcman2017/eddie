"""Live work in micro-batches: `python -m eddie.cli microbatch run …`.

A batch is one operating-system process, started through `scripts/ember-live.sh`. Three things bound it:

1. the batch cap (`config.BATCH_CAP_USD`), which the governor enforces in the ledger for every billable process:
   settled spend plus in-flight holds never pass it, whatever phase ceiling the process was given;
2. the phase ceiling, which this driver moves by exactly one batch at a time (`settled phase spend + batch`);
3. the health check between batches. The next ceiling is only handed out after a clean one.

The driver never holds the key and never calls the model. It reads the ledger read-only (integers, nano-USD),
sweeps dead reservations, starts the child, and decides from the child's result file (`EDDIE_RUN_RESULT`), never
from prose or from an exit code alone: exit 3 also means a chapter breaker, a missing input or Ctrl-C.

What it cannot do: a call already sent can be billed above its reservation if the provider ignores the output
limit. The governor charges it, trips the breaker and stops; the lifetime gate already holds that worst case.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from eddie.config import (
    BATCH_CAP_USD,
    DAILY_OVERRIDE_CEILING_USD,
    DEFAULT_DAILY_CAP_USD,
    NANO_PER_USD,
    RUN_CAP_HARD_CEILING_USD,
    RUN_CAP_UNCONFIRMED_MAX_USD,
    Settings,
    check_dated_confirmation,
    nano_to_usd,
    usd_to_nano,
)
from eddie.llm.ledger import Ledger

GATE_USD = Decimal("1.95")  # rolling 24 h plus one more batch must stay at or under this (the governor's cap is $2.00)
GATE_MARGIN_NANO = 50_000_000  # with a dated daily cap (`--daily-cap-usd`) the gate sits this far under it
MIN_MINUTES = 1.0  # a batch is not started with less than this left before `--stop-at`
MIN_BATCH_NANO = 40_000_000  # the largest possible single hold is $0.0354: a smaller batch could admit nothing
ADVANCE_KINDS = frozenset({"budget:run", "max-calls", "max-minutes"})  # stops that mean "this batch is used up"
KINDS = ("run-ember", "decompile")
# never inherited by a batch: variables that could raise a cap, and a key in the environment
SCRUB_ENV = ("EDDIE_LIFETIME_CAP_USD", "EDDIE_DAILY_CAP_USD", "EDDIE_DAILY_CAP_CONFIRM", "EDDIE_RUN_CAP_USD",
             "EDDIE_RUN_CAP_CONFIRM", "META_API_KEY", "META_API_KEY_FILE")
PAUSE_FILE = "MICROBATCH_PAUSE"
LOG_NAME = "microbatch.jsonl"


def usd(nano: int) -> str:
    return f"${nano / NANO_PER_USD:.6f}"


def amount(nano: int) -> str:
    """A cap as the CLI takes it: plain decimal dollars, exact to the nano."""
    return format(nano_to_usd(nano).normalize(), "f")


# --- the ledger, read-only --------------------------------------------------------------------------


@dataclass(frozen=True)
class View:
    committed: int  # settled + orphan-charged + adjustments: what the lifetime cap counts
    rolling: int  # the same, over the last 24 hours
    inflight: int  # reservations not yet settled or released
    anomalous: int
    orphans: int
    breaker: str
    failures: int  # the breaker's consecutive failed calls
    runs: int
    newest_run: tuple[str, int, int] | None  # run id, pid, the cap it was registered with
    phase: int  # this phase's spend (settled, plus anything still reserved)


def view(settings: Settings, phase: str, *, now: float | None = None) -> View:
    from eddie.pipeline.orchestrator import phase_spend_nano

    con = sqlite3.connect(f"file:{settings.ledger_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        one = lambda q, *a: con.execute(q, a).fetchone()[0]  # noqa: E731
        br = con.execute("SELECT state, consecutive_failures FROM breaker WHERE id = 1").fetchone()
        run = con.execute("SELECT run_id, pid, run_cap_nano FROM runs ORDER BY started_at DESC, rowid DESC LIMIT 1").fetchone()
        return View(
            committed=Ledger._committed(con),
            rolling=Ledger._daily_committed(con, now or time.time()),
            inflight=int(one("SELECT COUNT(*) FROM calls WHERE billable = 1 AND state IN ('reserved', 'dispatched')")),
            anomalous=int(one("SELECT COUNT(*) FROM calls WHERE anomalies IS NOT NULL AND anomalies <> '[]'")),
            orphans=int(one("SELECT COUNT(*) FROM calls WHERE state = 'orphan_charged'")),
            breaker=br["state"], failures=int(br["consecutive_failures"]),
            runs=int(one("SELECT COUNT(*) FROM runs")),
            newest_run=(run["run_id"], int(run["pid"]), int(run["run_cap_nano"])) if run else None,
            phase=phase_spend_nano(settings.ledger_path, phase),
        )
    finally:
        con.close()


def sweep(settings: Settings) -> None:
    """Release reservations whose process is gone. Only `reserve()` sweeps by itself, so without this a batch
    that died would leave a hold in flight and the loop would wait for it for ever."""
    Ledger(settings.ledger_path, billable=True, create=False).sweep()


def trip(settings: Settings, reason: str) -> None:
    """The kill switch and the breaker, both manual-reset only (`budget reset-breaker`)."""
    from eddie.llm.governor import caps_from_settings, write_status_snapshot

    settings.kill_switch_path.parent.mkdir(parents=True, exist_ok=True)
    settings.kill_switch_path.write_text(reason + "\n")
    ledger = Ledger(settings.ledger_path, billable=True, create=False)
    ledger.trip(f"micro-batch: {reason}")
    write_status_snapshot(ledger, caps_from_settings(settings), settings)


def audit_problems(settings: Settings, dbs: list[Path | None]) -> set[str]:
    from eddie.pipeline.orchestrator import audit

    found: set[str] = set()
    for db in dbs:
        found |= {f"{db or 'canonical'}: {p}" for p in audit(settings, db=db)}
    return found


# --- a session ------------------------------------------------------------------------------------------


@dataclass
class Session:
    kind: str  # run-ember | decompile
    phase: str
    session_cap_nano: int
    confirm: str  # "<session cap>:<YYYY-MM-DD>", typed by the operator: the only cap confirmation there is
    extra: list[str] = field(default_factory=list)  # the live command's own arguments (chapters, products, …)
    db: Path | None = None  # decompile: the preview database
    wrapper: Path | None = None  # scripts/ember-live.sh
    calibrate: bool = False  # run exactly one batch, then stop for a look
    max_batches: int = 40
    gate_nano: int = usd_to_nano(GATE_USD)
    batch_nano: int = usd_to_nano(BATCH_CAP_USD)
    check_pid: bool = True  # the wrapper execs the CLI, so the run's pid is the child's
    # A rolling 24 h cap above the default, for this session's date only: the operator types it with its own dated
    # confirmation, the driver hands both to every batch (the only way one reaches a batch: see SCRUB_ENV).
    daily_cap_nano: int | None = None
    confirm_daily: str = ""  # "<daily cap>:<YYYY-MM-DD>"
    ledger_stop_nano: int | None = None  # no batch starts if the ledger plus that batch would pass this total
    stop_at: dt.datetime | None = None  # no batch starts after this local time; a batch gets --max-minutes up to it

    @property
    def date(self) -> str:
        return self.confirm.rpartition(":")[2]


def command(s: Session, cap_nano: int, *, max_minutes: float | None = None) -> list[str]:
    """The batch's command line: the phase ceiling and, above the unconfirmed limit, its dated confirmation,
    minted for the session's date only. `max_minutes` is what is left before the session's stop time."""
    cap = amount(cap_nano)
    confirm = ["--confirm-run-cap", f"{cap}:{s.date}"] if cap_nano > usd_to_nano(RUN_CAP_UNCONFIRMED_MAX_USD) else []
    head = [str(s.wrapper)] if s.wrapper else [sys.executable, "-m", "eddie.cli"]
    if s.kind == "run-ember":
        extra = list(s.extra)
        if "--concurrency" not in extra:  # one call at a time: at most one call can ever be billed past its hold
            extra += ["--concurrency", "1"]
        if max_minutes is not None and "--max-minutes" not in extra:
            extra += ["--max-minutes", f"{min(max(max_minutes, 0.05), 240.0):.2f}"]
        return [*head, "--run-cap-usd", cap, *confirm, "run-ember", "--phase", s.phase, *extra]
    return [*head, "decompile", "run", "--provider", "ember", "--phase", s.phase, "--db", str(s.db),
            "--max-spend-usd", cap, *confirm, "--resume-at-cap", *s.extra]


def dry_run_command(s: Session, cap_nano: int) -> list[str]:
    """The $0 forecast of the whole session (no key, no gateway): decompile's exits 3 when it does not fit."""
    if s.kind == "run-ember":
        return [sys.executable, "-m", "eddie.cli", "run-ember", "--phase", s.phase, "--dry-run", *s.extra]
    return [sys.executable, "-m", "eddie.cli", "decompile", "run", "--provider", "ember", "--phase", s.phase, "--db",
            str(s.db), "--max-spend-usd", amount(cap_nano), "--dry-run", *s.extra]


def child_env(result: Path, batch_nano: int, base: dict[str, str] | None = None, *,
              daily: tuple[int, str] | None = None) -> dict[str, str]:
    """`daily` is (cap in nano-USD, date): the session's confirmed daily cap, minted for that date only."""
    env = dict(os.environ if base is None else base)
    for key in SCRUB_ENV:
        env.pop(key, None)
    env["EDDIE_RUN_RESULT"] = str(result)
    env["EDDIE_BATCH_CAP_USD"] = amount(batch_nano)  # the last batch of a session may be smaller, never larger
    if daily is not None:  # set after the scrub: nothing inherited can raise a cap, only what the operator confirmed
        env["EDDIE_DAILY_CAP_USD"] = amount(daily[0])
        env["EDDIE_DAILY_CAP_CONFIRM"] = f"{amount(daily[0])}:{daily[1]}"
    return env


def _spawn(cmd: list[str], env: dict[str, str]) -> tuple[int, int]:
    """Run one batch to its end and return (exit code, pid). Ctrl-C reaches the child too (same terminal): it
    stops scheduling and lets what is in flight settle, and this waits for that."""
    proc = subprocess.Popen(cmd, env=env)  # noqa: S603 - our own wrapper and CLI
    while True:
        try:
            return proc.wait(), proc.pid
        except KeyboardInterrupt:
            continue


def _dry(cmd: list[str]) -> int:
    return subprocess.run(cmd, check=False).returncode  # noqa: S603


class Log:
    """Append-only JSON lines, one file for every session: a `start` before each batch and an `end` after its
    health check, so a driver that died in between leaves a batch that the next start verifies first."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, **row: Any) -> None:
        row = {"t": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **row}
        with open(self.path, "a") as fh:
            fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def unfinished(self) -> dict[str, Any] | None:
        """The newest batch with a `start` and no `end`."""
        ended = {(r.get("session"), r.get("batch")) for r in self.rows() if r.get("event") == "end"}
        starts = [r for r in self.rows() if r.get("event") == "start" and (r.get("session"), r.get("batch")) not in ended]
        return starts[-1] if starts else None


@dataclass
class Check:
    violations: list[str] = field(default_factory=list)  # trip the kill switch
    stops: list[str] = field(default_factory=list)  # stop and report, nothing tripped

    @property
    def clean(self) -> bool:
        return not self.violations and not self.stops


def health(v0: View, v1: View, *, batch_nano: int, pid: int | None, new_audit: set[str], check_pid: bool = True) -> Check:
    """Everything a batch must leave true before the next ceiling is handed out."""
    c = Check()
    delta, phase_delta = v1.committed - v0.committed, v1.phase - v0.phase
    if delta > batch_nano:
        c.violations.append(f"the batch settled {usd(delta)}, above its cap {usd(batch_nano)}")
    if delta != phase_delta and v1.inflight == 0:
        c.violations.append(f"the ledger grew by {usd(delta)} but the phase by {usd(phase_delta)}: something else spent")
    if v1.anomalous > v0.anomalous:
        c.violations.append(f"{v1.anomalous - v0.anomalous} new anomalous call(s)")
    if v1.breaker != "closed":
        c.violations.append(f"the breaker is {v1.breaker}")
    if new_audit:
        c.violations.append(f"the audit found {len(new_audit)} new problem(s): " + "; ".join(sorted(new_audit)[:3]))
    new_runs = v1.runs - v0.runs
    if new_runs > 1:
        c.violations.append(f"{new_runs} runs were registered during one batch")
    if new_runs == 1 and v1.newest_run is not None:
        _, run_pid, cap = v1.newest_run
        if cap > batch_nano:
            c.violations.append(f"the batch's run was registered with a cap of {usd(cap)}, above {usd(batch_nano)}")
        if check_pid and pid is not None and run_pid != pid:
            c.stops.append(f"the run in the ledger belongs to pid {run_pid}, not to this batch's process {pid}")
    if v1.orphans > v0.orphans:
        c.stops.append(f"{v1.orphans - v0.orphans} call(s) were charged without a usable answer (orphan charge)")
    if v1.failures > 0:
        c.stops.append(f"{v1.failures} failed call(s) in a row on the breaker's counter")
    if v1.inflight:
        c.stops.append(f"{v1.inflight} reservation(s) still in flight after the sweep")
    return c


def _breakers(outcomes: list[dict[str, Any]], fails: dict[str, int], streak: list[int]) -> str | None:
    """The decompiler's breakers, counted across batches (each batch is a new process and starts its own at 0)."""
    from eddie.decompile.run import CHAPTER_BREAKER, PRODUCT_BREAKER

    for o in outcomes:
        product = o.get("product")
        if o.get("breaker"):
            return f"{product} stopped itself: its replies kept failing their checks"
        if product == "chapter-result":
            streak[0] = 0 if o.get("ok") else streak[0] + 1
            if streak[0] >= CHAPTER_BREAKER:
                return f"{streak[0]} chapters in a row ended with no passing version"
        elif product:
            fails[product] = 0 if o.get("ok") else fails.get(product, 0) + 1
            if fails[product] >= PRODUCT_BREAKER:
                return f"{product}: {fails[product]} replies in a row failed their checks (counted across batches)"
    return None


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def run_session(s: Session, settings: Settings, *, log: Callable[[str], None] = print,
                spawn: Callable[[list[str], dict[str, str]], tuple[int, int]] = _spawn,
                dry: Callable[[list[str]], int] = _dry, today: Callable[[], dt.date] = dt.date.today,
                now: Callable[[], dt.datetime] = dt.datetime.now) -> dict[str, Any]:
    """Run batches until the work is finished, the session cap is used, or anything is not clean. Returns the
    outcome: status finished | calibrated | cap-reached | stopped | tripped | refused, with the reason."""
    if s.kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    state = settings.data_dir / "state"
    state.mkdir(parents=True, exist_ok=True)  # the result files and the pause file live here
    journal = Log(settings.data_dir / "logs" / LOG_NAME)
    session = uuid.uuid4().hex[:10]
    dbs: list[Path | None] = [None, *([s.db] if s.db else [])]

    def out(status: str, reason: str, **more: Any) -> dict[str, Any]:
        journal.write(event="session-end", session=session, phase=s.phase, status=status, reason=reason, **more)
        log(f"micro-batch session {session}: {status}: {reason}")
        return {"session": session, "status": status, "reason": reason, **more}

    cap_usd = nano_to_usd(s.session_cap_nano)
    if not check_dated_confirmation(cap_usd, s.confirm, today=today()):
        return out("refused", f"--confirm-session must be {amount(s.session_cap_nano)}:{today().isoformat()} "
                              "(the session cap and today's date)")
    gate_nano, daily = s.gate_nano, None
    if s.daily_cap_nano is not None:
        daily_usd = nano_to_usd(s.daily_cap_nano)
        if not DEFAULT_DAILY_CAP_USD < daily_usd <= DAILY_OVERRIDE_CEILING_USD:
            return out("refused", f"the daily cap must be above ${DEFAULT_DAILY_CAP_USD} and at most "
                                  f"${DAILY_OVERRIDE_CEILING_USD}, not {usd(s.daily_cap_nano)}")
        if not check_dated_confirmation(daily_usd, s.confirm_daily, today=today()):
            return out("refused", f"--confirm-daily must be {amount(s.daily_cap_nano)}:{today().isoformat()} "
                                  "(the daily cap and today's date)")
        gate_nano, daily = s.daily_cap_nano - GATE_MARGIN_NANO, (s.daily_cap_nano, s.date)
    if not settings.ledger_path.exists():
        return out("refused", "no ledger: run `budget init` first")
    sweep(settings)
    open_batch = journal.unfinished()
    v = view(settings, s.phase)
    baseline = audit_problems(settings, dbs)
    if open_batch is not None:  # a driver died between a batch's end and its health check: check it now
        v_then = View(**{**asdict(v), **{k: open_batch["before"][k] for k in ("committed", "phase", "anomalous", "orphans",
                                                                                "runs")}})
        if open_batch.get("phase") != s.phase:
            v_then = View(**{**asdict(v_then), "phase": v.phase - (v.committed - v_then.committed)})
        c = health(v_then, v, batch_nano=int(open_batch["batch_nano"]), pid=None, new_audit=set(), check_pid=False)
        journal.write(event="end", session=open_batch["session"], batch=open_batch["batch"], recovered=True,
                      delta_nano=v.committed - v_then.committed, violations=c.violations, stops=c.stops)
        log(f"recovered batch {open_batch['batch']} of session {open_batch['session']}: settled "
            f"{usd(v.committed - v_then.committed)}; " + ("clean" if c.clean else "; ".join(c.violations + c.stops)))
        if c.violations:
            trip(settings, c.violations[0])
            return out("tripped", c.violations[0])
        if c.stops:
            return out("stopped", c.stops[0])
    start_committed, start_phase = v.committed, v.phase
    journal.write(event="session-start", session=session, kind=s.kind, phase=s.phase,
                  session_cap_nano=s.session_cap_nano, committed_nano=v.committed, phase_nano=v.phase,
                  rolling_nano=v.rolling, extra=s.extra, baseline_audit=sorted(baseline), gate_nano=gate_nano,
                  daily_cap_nano=s.daily_cap_nano, ledger_stop_nano=s.ledger_stop_nano,
                  stop_at=s.stop_at.isoformat(timespec="minutes") if s.stop_at else None)
    log(f"micro-batch session {session}: {s.kind} phase {s.phase}; cap {usd(s.session_cap_nano)} in batches of "
        f"{usd(s.batch_nano)}; ledger {usd(v.committed)}, phase {usd(v.phase)}, rolling 24 h {usd(v.rolling)}"
        + (f"; daily cap {usd(s.daily_cap_nano)} for {s.date} only" if s.daily_cap_nano is not None else "")
        + (f"; ledger stop line {usd(s.ledger_stop_nano)}" if s.ledger_stop_nano is not None else "")
        + (f"; stops at {s.stop_at:%H:%M}" if s.stop_at else ""))
    if v.rolling + s.session_cap_nano > gate_nano:
        return out("refused", f"rolling 24 h {usd(v.rolling)} + this session's cap {usd(s.session_cap_nano)} is above the "
                              f"gate {usd(gate_nano)}")
    code = dry(dry_run_command(s, start_phase + s.session_cap_nano))
    if code != 0:
        return out("refused", f"the $0 forecast of the whole session does not fit its cap (dry run exit {code})")

    fails: dict[str, int] = {}
    streak = [0]
    batches: list[dict[str, Any]] = []
    for n in range(1, s.max_batches + 1):
        if today().isoformat() != s.date:
            return out("stopped", "the date changed: this session's confirmation was for " + s.date, batches=batches)
        if (state / PAUSE_FILE).exists():
            return out("stopped", f"paused: {state / PAUSE_FILE} is present", batches=batches)
        if settings.kill_switch_path.exists():
            return out("stopped", "the kill switch is present", batches=batches)
        minutes = None
        if s.stop_at is not None:
            minutes = (s.stop_at - now()).total_seconds() / 60
            if minutes < MIN_MINUTES:
                return out("stopped", f"the stop time {s.stop_at:%H:%M} is reached", batches=batches,
                           spent_nano=view(settings, s.phase).committed - start_committed)
        sweep(settings)
        v0 = view(settings, s.phase)
        spent = v0.committed - start_committed
        batch = min(s.batch_nano, s.session_cap_nano - spent)
        if s.ledger_stop_nano is not None:
            if s.ledger_stop_nano - v0.committed < MIN_BATCH_NANO:
                return out("stopped", f"the ledger stop line {usd(s.ledger_stop_nano)} is reached: the ledger is at "
                                      f"{usd(v0.committed)}", batches=batches, spent_nano=spent)
            batch = min(batch, s.ledger_stop_nano - v0.committed)
        gate = [why for bad, why in (
            (v0.breaker != "closed", f"the breaker is {v0.breaker}"),
            (v0.failures > 0, f"{v0.failures} failed call(s) in a row on the breaker's counter"),
            (v0.inflight > 0, f"{v0.inflight} reservation(s) in flight"),
            (v0.rolling + batch > gate_nano, f"rolling 24 h {usd(v0.rolling)} + {usd(batch)} is above {usd(gate_nano)}"),
            (v0.phase + batch > usd_to_nano(RUN_CAP_HARD_CEILING_USD), f"phase {s.phase} would pass its "
                                                                         f"${RUN_CAP_HARD_CEILING_USD} ceiling"),
        ) if bad]
        if gate:
            return out("stopped", gate[0], batches=batches)
        if batch < MIN_BATCH_NANO:
            return out("cap-reached", f"the session has {usd(max(s.session_cap_nano - spent, 0))} left of "
                                      f"{usd(s.session_cap_nano)}: less than one call can hold", batches=batches,
                       spent_nano=spent)
        cap = v0.phase + batch
        result = state / f"microbatch-{session}-{n}.json"
        result.unlink(missing_ok=True)
        cmd = command(s, cap, max_minutes=minutes)
        journal.write(event="start", session=session, batch=n, phase=s.phase, cap_nano=cap, batch_nano=batch,
                      before={"committed": v0.committed, "phase": v0.phase, "anomalous": v0.anomalous,
                              "orphans": v0.orphans, "runs": v0.runs})
        log(f"batch {n}: phase ceiling {usd(cap)} (settled {usd(v0.phase)} + {usd(batch)}); session so far {usd(spent)}")
        code, pid = spawn(cmd, child_env(result, batch, daily=daily))
        sweep(settings)
        v1 = view(settings, s.phase)
        new_audit = audit_problems(settings, dbs) - baseline
        c = health(v0, v1, batch_nano=batch, pid=pid, new_audit=new_audit, check_pid=s.check_pid)
        res = _read_result(result)
        delta = v1.committed - v0.committed
        row = {"batch": n, "cap_nano": cap, "delta_nano": delta, "exit": code, "calls": (res or {}).get("calls"),
               "stop_kind": (res or {}).get("stop_kind"), "violations": c.violations, "stops": c.stops}
        batches.append(row)
        journal.write(event="end", session=session, phase=s.phase, committed_nano=v1.committed, phase_nano=v1.phase,
                      rolling_nano=v1.rolling, stopped=(res or {}).get("stopped"), **row)
        log(f"batch {n}: exit {code}, settled {usd(delta)}, {(res or {}).get('calls', '?')} calls, "
            f"stop kind {(res or {}).get('stop_kind')}; ledger {usd(v1.committed)}; "
            + ("health clean" if c.clean else "NOT CLEAN: " + "; ".join(c.violations + c.stops)))
        total = v1.committed - start_committed
        if c.violations:
            trip(settings, c.violations[0])
            return out("tripped", c.violations[0], batches=batches, spent_nano=total)
        if c.stops:
            return out("stopped", c.stops[0], batches=batches, spent_nano=total)
        if res is None:
            return out("stopped", f"batch {n} left no result file (exit {code}): nothing says why it ended",
                       batches=batches, spent_nano=total)
        broke = _breakers(res.get("outcomes") or [], fails, streak)
        if broke:
            return out("stopped", broke, batches=batches, spent_nano=total)
        if code == 0 and not res.get("stopped"):
            return out("finished", f"the work is done after {n} batch(es), {usd(total)}", batches=batches, spent_nano=total)
        if not (code == 3 and res.get("stop_kind") in ADVANCE_KINDS):
            return out("stopped", f"batch {n} stopped ({res.get('stop_kind')}): {res.get('stopped') or res.get('refused')}",
                       batches=batches, spent_nano=total)
        if delta <= 0:
            return out("stopped", f"batch {n} stopped at its cap without settling anything: no progress",
                       batches=batches, spent_nano=total)
        if s.calibrate:
            return out("calibrated", f"calibration batch done: {usd(delta)}; read it, then run the session again",
                       batches=batches, spent_nano=total)
    return out("stopped", f"--max-batches {s.max_batches} reached", batches=batches,
               spent_nano=view(settings, s.phase).committed - start_committed)


def report(settings: Settings) -> list[str]:
    """Every session and batch on record: what the README's spend section quotes."""
    rows = Log(settings.data_dir / "logs" / LOG_NAME).rows()
    ends = [r for r in rows if r.get("event") == "end"]
    lines = [f"micro-batches on record: {len(ends)} in {len({r.get('session') for r in ends})} session(s)"]
    for r in rows:
        if r.get("event") == "session-start":
            lines.append(f"  session {r['session']}  {r['t']}  {r['kind']} {r['phase']}  cap {usd(r['session_cap_nano'])}")
        elif r.get("event") == "end":
            lines.append(f"    batch {r['batch']:>2}  settled {usd(r.get('delta_nano', 0))}  calls {r.get('calls')}  "
                         f"exit {r.get('exit')}  {r.get('stop_kind') or 'finished'}"
                         + ("  RECOVERED" if r.get("recovered") else "")
                         + ("  NOT CLEAN" if r.get("violations") or r.get("stops") else ""))
        elif r.get("event") == "session-end":
            lines.append(f"  -> {r['status']}: {r['reason']}")
    if ends:
        worst = max(int(r.get("delta_nano") or 0) for r in ends)
        lines.append(f"largest batch {usd(worst)}; total {usd(sum(int(r.get('delta_nano') or 0) for r in ends))}")
    return lines
