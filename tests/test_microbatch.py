"""The micro-batch driver, offline: a fake child process spends on a temp ledger through the real governor.

What must hold: a batch never settles more than its cap; the phase ceiling moves by exactly one batch over
settled spend; the driver advances only after a clean health check on a stop that means "this batch is used
up"; everything else stops it; a violation trips the kill switch.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from eddie.config import ConfigError, load_settings
from eddie.llm.errors import BudgetExceededError
from eddie.llm.governor import SpendGovernor
from eddie.llm.pricing import reserve_nano
from eddie.pipeline import microbatch as mb
from eddie.pipeline.calls import make_tag
from eddie.pipeline.orchestrator import phase_spend_nano
from tests.govhelpers import billable_governor, fixed_estimate

DAY = dt.date(2026, 12, 1)
PHASE = "links"
COST = 20_000_000  # what one fake call settles at: $0.02
EST, MAX_OUT = 100_000, 32_768  # its hold: $0.0264
HOLD = reserve_nano(EST, MAX_OUT)


class FakeChild:
    """Stands in for `scripts/ember-live.sh …`: one governor run per call of it, like one process per batch."""

    def __init__(self, *, total: int = 10, modes: dict[int, str] | None = None, phase: str = PHASE) -> None:
        self.total, self.modes, self.phase = total, modes or {}, phase
        self.done = 0
        self.cmds: list[list[str]] = []
        self.envs: list[dict[str, str]] = []

    def __call__(self, cmd: list[str], env: dict[str, str]) -> tuple[int, int]:
        self.cmds.append(cmd)
        self.envs.append(env)
        mode = self.modes.get(len(self.cmds), "normal")
        flag = "--run-cap-usd" if "--run-cap-usd" in cmd else "--max-spend-usd"
        cap = Decimal(cmd[cmd.index(flag) + 1])
        settings = load_settings({**os.environ, "EDDIE_BATCH_CAP_USD": env["EDDIE_BATCH_CAP_USD"]}, run_cap_usd=cap,
                                 run_cap_confirmed=True)
        left = min(settings.run_cap_nano - phase_spend_nano(settings.ledger_path, self.phase), settings.batch_cap_nano)
        gov = SpendGovernor(replace(settings, run_cap_nano=left), billable=True)
        calls, stopped, kind, outcomes = 0, None, None, []

        def call(tag: str, actual: int = COST, **extra) -> None:
            res = gov.reserve(backend="ember", region="R3.arbiter", effort="high", max_output=MAX_OUT,
                              estimate=fixed_estimate(EST), body_sha256="0" * 64, allow_unbounded=False, tag=tag)
            gov.dispatch(res)
            if extra.pop("orphan", False):
                gov.ledger.orphan_charge(res.call_id, http_status=None, error="no usage came back")
                return
            gov.ledger.settle(res.call_id, actual_nano=actual, shadow_nano=actual, input_tokens=EST // 3, cached_tokens=0,
                              output_tokens=2_000, reasoning_tokens=0, response_id=f"resp_{res.call_id[:8]}",
                              status="completed", http_status=200, latency_ms=5, **extra)

        if mode == "ping":
            call("ping")
        if mode == "anomaly":
            call(make_tag(self.phase, f"slot-anomaly-{len(self.cmds)}", 0), anomalies=["output above max_output_tokens"])
        if mode == "orphan":
            call(make_tag(self.phase, f"slot-orphan-{len(self.cmds)}", 0), orphan=True)
        if mode == "overspend":
            call(make_tag(self.phase, f"slot-big-{len(self.cmds)}", 0), actual=150_000_000)
        while self.done < self.total and mode not in ("chapter-breaker", "hard"):
            try:
                call(make_tag(self.phase, f"slot-{self.done}", 0))
            except BudgetExceededError as exc:
                stopped, kind = str(exc), f"budget:{exc.kind}"
                break
            self.done += 1
            calls += 1
            if mode == "fail-reply":
                outcomes.append({"product": "audit", "ok": False})
                stopped, kind = "run cap: stopped after a failing reply", "budget:run"
                break
        if mode == "chapter-breaker":
            stopped, kind = "3 chapters in a row ended with no passing version", "chapter-breaker"
        code = 3 if stopped else 0
        if mode == "hard":
            stopped, kind, code = "3 failed calls in a row", "strikes", 4
        if mode != "no-result":
            Path(env["EDDIE_RUN_RESULT"]).write_text(json.dumps(
                {"phase": self.phase, "stopped": stopped, "hard": code == 4, "stop_kind": kind, "exit_code": code,
                 "calls": calls, "cost_nano": calls * COST, "outcomes": outcomes}))
        return code, os.getpid()


@pytest.fixture
def ledger():
    billable_governor()  # creates the temp canonical ledger and its anchor
    return load_settings()


def session(**over) -> mb.Session:
    base = dict(kind="run-ember", phase=PHASE, session_cap_nano=400_000_000, confirm="0.4:2026-12-01",
                wrapper=Path("/nonexistent/ember-live.sh"))
    base.update(over)
    return mb.Session(**base)


def go(s: mb.Session, settings, child, **over):
    lines: list[str] = []
    kw = dict(log=lines.append, spawn=child, dry=lambda cmd: 0, today=lambda: DAY)
    kw.update(over)
    return mb.run_session(s, settings, **kw), lines


def caps(child: FakeChild) -> list[Decimal]:
    return [Decimal(c[c.index("--run-cap-usd") + 1]) for c in child.cmds]


def test_the_ceiling_moves_by_exactly_one_batch_over_settled_spend(ledger):
    child = FakeChild(total=10)
    res, _ = go(session(), ledger, child)
    assert res["status"] == "finished", res
    deltas = [b["delta_nano"] for b in res["batches"]]
    assert deltas == [4 * COST, 4 * COST, 2 * COST]  # four calls fit one $0.10 batch: 3 settled + a $0.0264 hold
    assert all(d <= 100_000_000 for d in deltas)
    assert caps(child) == [Decimal("0.1"), Decimal("0.18"), Decimal("0.26")]  # settled phase spend + 0.10, each time
    assert "--confirm-run-cap" not in child.cmds[0]  # $0.10 needs no confirmation
    assert child.cmds[1][child.cmds[1].index("--confirm-run-cap") + 1] == "0.18:2026-12-01"
    assert all(e["EDDIE_BATCH_CAP_USD"] == "0.1" for e in child.envs)
    assert all(c[-2:] == ["--concurrency", "1"] for c in child.cmds)
    events = [(r["event"], r.get("batch")) for r in mb.Log(ledger.data_dir / "logs" / mb.LOG_NAME).rows()]
    assert events == [("session-start", None), ("start", 1), ("end", 1), ("start", 2), ("end", 2), ("start", 3), ("end", 3),
                      ("session-end", None)]
    assert res["spent_nano"] == 10 * COST == mb.view(ledger, PHASE).phase


def test_one_process_cannot_pass_the_batch_cap_whatever_ceiling_it_is_given(ledger):
    settings = load_settings({**os.environ, "EDDIE_RUN_CAP_USD": "1.50", "EDDIE_RUN_CAP_CONFIRM": f"1.50:{dt.date.today()}"})
    assert settings.run_cap_nano == 1_500_000_000  # the ceiling it asked for is kept as asked
    gov = SpendGovernor(settings, billable=True)
    assert gov.caps.run_nano == 100_000_000  # what the ledger holds it to
    n = 0
    with pytest.raises(BudgetExceededError) as exc:
        for _ in range(50):
            res = gov.reserve(backend="ember", region="R3.arbiter", effort="high", max_output=MAX_OUT,
                              estimate=fixed_estimate(EST), body_sha256="0" * 64, allow_unbounded=False, tag="x")
            n += 1
            assert res.reserved_nano == HOLD
    assert exc.value.kind == "run" and n == 100_000_000 // HOLD == 3
    assert mb.view(settings, PHASE).newest_run[2] == 100_000_000  # and the run is registered with that figure


def test_the_session_cap_shrinks_the_last_batch_and_then_ends_the_session(ledger):
    child = FakeChild(total=50)
    res, _ = go(session(session_cap_nano=150_000_000, confirm="0.15:2026-12-01"), ledger, child)
    assert res["status"] == "cap-reached", res
    assert [b["delta_nano"] for b in res["batches"]] == [4 * COST, 3 * COST]  # the second batch had only $0.07
    assert [e["EDDIE_BATCH_CAP_USD"] for e in child.envs] == ["0.1", "0.07"]
    assert res["spent_nano"] <= 150_000_000


@pytest.mark.parametrize("mode, status, tripped", [
    ("chapter-breaker", "stopped", False),  # exit 3, but not a cap stop
    ("hard", "stopped", False),
    ("no-result", "stopped", False),
    ("orphan", "stopped", False),
    ("anomaly", "tripped", True),
    ("ping", "tripped", True),  # spend outside the phase
    ("overspend", "tripped", True),
])
def test_anything_but_a_clean_cap_stop_ends_the_session(ledger, mode, status, tripped):
    child = FakeChild(total=50, modes={2: mode})
    res, _ = go(session(), ledger, child)
    assert res["status"] == status, res
    assert len(child.cmds) == 2  # no third batch, whatever the second one's exit code was
    assert ledger.kill_switch_path.exists() is tripped
    assert (mb.view(ledger, PHASE).breaker == "open") is tripped


def test_breakers_are_counted_across_batches(ledger):
    child = FakeChild(total=50, modes={1: "fail-reply", 2: "fail-reply", 3: "fail-reply"})
    res, _ = go(session(), ledger, child)
    assert res["status"] == "stopped" and "counted across batches" in res["reason"], res
    assert len(child.cmds) == 2  # the second failing reply in a row, though each batch saw only one


def test_a_session_needs_its_dated_confirmation_and_stops_when_the_date_changes(ledger):
    child = FakeChild()
    res, _ = go(session(confirm="0.4:2026-11-30"), ledger, child)
    assert res["status"] == "refused" and not child.cmds
    res, _ = go(session(confirm="0.5:2026-12-01"), ledger, child)
    assert res["status"] == "refused" and not child.cmds  # the amount must be the session cap
    days = iter([DAY, DAY, DAY, DAY + dt.timedelta(days=1)])
    res, _ = go(session(), ledger, FakeChild(total=50), today=lambda: next(days, DAY + dt.timedelta(days=1)))
    assert res["status"] == "stopped" and "date changed" in res["reason"]
    assert len(res["batches"]) == 2


def test_the_gates_refuse_before_any_batch(ledger):
    child = FakeChild()
    res, _ = go(session(gate_nano=300_000_000), ledger, child)  # rolling 24 h + the session cap would pass the gate
    assert res["status"] == "refused" and "gate" in res["reason"] and not child.cmds
    res, _ = go(session(), ledger, child, dry=lambda cmd: 3)  # the whole session's forecast does not fit
    assert res["status"] == "refused" and "forecast" in res["reason"] and not child.cmds
    (ledger.data_dir / "state").mkdir(parents=True, exist_ok=True)
    (ledger.data_dir / "state" / mb.PAUSE_FILE).write_text("")
    res, _ = go(session(), ledger, child)
    assert res["status"] == "stopped" and "paused" in res["reason"] and not child.cmds


def test_a_dated_daily_cap_reaches_every_batch_and_needs_its_own_confirmation(ledger):
    child = FakeChild()
    for bad in (dict(daily_cap_nano=5_500_000_000, confirm_daily="5.5:2026-11-30"),  # confirmed for another day
                dict(daily_cap_nano=5_500_000_000, confirm_daily="5.4:2026-12-01"),  # or for another amount
                dict(daily_cap_nano=5_500_000_000),  # or not at all
                dict(daily_cap_nano=5_600_000_000, confirm_daily="5.6:2026-12-01"),  # above the code's ceiling
                dict(daily_cap_nano=2_000_000_000, confirm_daily="2:2026-12-01")):  # not a raise at all
        res, _ = go(session(**bad), ledger, child)
        assert res["status"] == "refused" and "daily" in res["reason"] and not child.cmds, bad
    # the default gate ($0.30 here) would refuse this session; a confirmed daily cap puts the gate $0.05 under itself
    res, _ = go(session(gate_nano=300_000_000), ledger, child)
    assert res["status"] == "refused" and not child.cmds
    res, lines = go(session(gate_nano=300_000_000, daily_cap_nano=5_500_000_000, confirm_daily="5.5:2026-12-01"),
                    ledger, child)
    assert res["status"] == "finished" and len(child.cmds) == 3, res
    assert any("daily cap $5.50" in ln and "2026-12-01 only" in ln for ln in lines)
    for env in child.envs:  # exactly the two variables, minted for the session's date
        assert env["EDDIE_DAILY_CAP_USD"] == "5.5" and env["EDDIE_DAILY_CAP_CONFIRM"] == "5.5:2026-12-01"
    assert load_settings(child.envs[0], today=DAY).daily_cap_nano == 5_500_000_000
    with pytest.raises(ConfigError):  # the day after, the same environment is refused
        load_settings(child.envs[0], today=DAY + dt.timedelta(days=1))
    start = [r for r in mb.Log(ledger.data_dir / "logs" / mb.LOG_NAME).rows() if r["event"] == "session-start"][-1]
    assert start["gate_nano"] == 5_450_000_000 and start["daily_cap_nano"] == 5_500_000_000
    plain = FakeChild(total=3, phase="wheel")
    go(session(phase="wheel"), ledger, plain)  # without the flag nothing about the day reaches a batch
    assert not any(k.startswith("EDDIE_DAILY_CAP") for k in plain.envs[0])


def test_the_ledger_stop_line_ends_a_session_with_nothing_tripped(ledger):
    child = FakeChild(total=50)
    res, _ = go(session(ledger_stop_nano=150_000_000), ledger, child)
    assert res["status"] == "stopped" and "stop line" in res["reason"], res
    # batch 1 had its full $0.10; batch 2 only what the line left ($0.07), so three calls instead of four
    assert [b["delta_nano"] for b in res["batches"]] == [4 * COST, 3 * COST]
    assert [e["EDDIE_BATCH_CAP_USD"] for e in child.envs] == ["0.1", "0.07"]
    v = mb.view(ledger, PHASE)
    assert v.committed == 7 * COST <= 150_000_000 and v.breaker == "closed" and not ledger.kill_switch_path.exists()
    res, _ = go(session(ledger_stop_nano=150_000_000), ledger, child)  # a new session under the same line starts nothing
    assert res["status"] == "stopped" and "stop line" in res["reason"] and len(child.cmds) == 2


def test_the_stop_time_starts_no_batch_and_bounds_the_one_in_progress(ledger):
    stop = dt.datetime(2026, 12, 1, 17, 30)
    child = FakeChild(total=50)
    res, _ = go(session(stop_at=stop), ledger, child, now=lambda: dt.datetime(2026, 12, 1, 17, 29, 30))
    assert res["status"] == "stopped" and "stop time 17:30" in res["reason"] and not child.cmds
    clock = iter([dt.datetime(2026, 12, 1, 17, 0)])
    res, _ = go(session(stop_at=stop), ledger, child, now=lambda: next(clock, dt.datetime(2026, 12, 1, 17, 31)))
    assert res["status"] == "stopped" and "stop time 17:30" in res["reason"] and len(child.cmds) == 1
    assert child.cmds[0][-4:] == ["--concurrency", "1", "--max-minutes", "30.00"]  # the batch must end by then too
    assert res["spent_nano"] == 4 * COST and not ledger.kill_switch_path.exists()
    own = mb.Session(kind="run-ember", phase="wheel", session_cap_nano=1, confirm="x", wrapper=Path("w.sh"),
                     extra=["--max-minutes", "5"])
    assert mb.command(own, 100_000_000, max_minutes=12.5)[-4:] == ["--max-minutes", "5", "--concurrency", "1"]
    dec = mb.Session(kind="decompile", phase="book-v4", session_cap_nano=1, confirm="x", wrapper=Path("w.sh"))
    assert "--max-minutes" not in mb.command(dec, 100_000_000, max_minutes=12.5)


def test_calibrate_runs_one_batch(ledger):
    child = FakeChild(total=50)
    res, _ = go(session(calibrate=True), ledger, child)
    assert res["status"] == "calibrated" and len(child.cmds) == 1 and res["spent_nano"] == 4 * COST


def test_an_unfinished_batch_is_verified_first(ledger):
    journal = mb.Log(ledger.data_dir / "logs" / mb.LOG_NAME)
    v = mb.view(ledger, PHASE)
    journal.write(event="start", session="dead", batch=7, phase=PHASE, cap_nano=100_000_000, batch_nano=100_000_000,
                  before={"committed": v.committed, "phase": v.phase, "anomalous": 0, "orphans": 0, "runs": v.runs})
    child = FakeChild(total=4)
    res, lines = go(session(), ledger, child)
    assert any("recovered batch 7" in ln and "clean" in ln for ln in lines)
    assert res["status"] == "finished"
    assert journal.unfinished() is None


def test_a_dead_reservation_is_swept_instead_of_stalling_the_loop(ledger, monkeypatch):
    gov = SpendGovernor(ledger, billable=True)
    gov.reserve(backend="ember", region="R3.arbiter", effort="high", max_output=MAX_OUT, estimate=fixed_estimate(EST),
                body_sha256="0" * 64, allow_unbounded=False, tag=make_tag(PHASE, "stale", 0))
    assert mb.view(ledger, PHASE).inflight == 1
    monkeypatch.setattr("eddie.llm.ledger.process_alive", lambda pid, start: False)  # its process is gone
    res, _ = go(session(), ledger, FakeChild(total=3))
    assert res["status"] == "finished" and mb.view(ledger, PHASE).inflight == 0


def test_the_command_lines_and_the_child_environment():
    run = mb.Session(kind="run-ember", phase="wheel", session_cap_nano=1, confirm="x:2026-12-01", wrapper=Path("w.sh"),
                     extra=["--batch-size", "18"])
    assert mb.command(run, 100_000_000) == ["w.sh", "--run-cap-usd", "0.1", "run-ember", "--phase", "wheel", "--batch-size",
                                            "18", "--concurrency", "1"]
    dec = mb.Session(kind="decompile", phase="book-v4", session_cap_nano=1, confirm="x:2026-12-01", wrapper=Path("w.sh"),
                     db=Path("p.sqlite"), extra=["--chapters", "2,5"])
    assert mb.command(dec, 231_456_789) == [
        "w.sh", "decompile", "run", "--provider", "ember", "--phase", "book-v4", "--db", "p.sqlite", "--max-spend-usd",
        "0.231456789", "--confirm-run-cap", "0.231456789:2026-12-01", "--resume-at-cap", "--chapters", "2,5"]
    assert mb.dry_run_command(dec, 500_000_000)[-5:] == ["--max-spend-usd", "0.5", "--dry-run", "--chapters", "2,5"]
    inherited = {"EDDIE_LIFETIME_CAP_USD": "9", "EDDIE_DAILY_CAP_USD": "9", "EDDIE_DAILY_CAP_CONFIRM": "9:x",
                 "META_API_KEY": "k", "PATH": "/bin"}
    env = mb.child_env(Path("r.json"), 70_000_000, inherited)
    assert env == {"PATH": "/bin", "EDDIE_RUN_RESULT": "r.json", "EDDIE_BATCH_CAP_USD": "0.07"}
    env = mb.child_env(Path("r.json"), 70_000_000, inherited, daily=(5_500_000_000, "2026-12-02"))
    assert env == {"PATH": "/bin", "EDDIE_RUN_RESULT": "r.json", "EDDIE_BATCH_CAP_USD": "0.07",
                   "EDDIE_DAILY_CAP_USD": "5.5", "EDDIE_DAILY_CAP_CONFIRM": "5.5:2026-12-02"}  # never what it inherited
