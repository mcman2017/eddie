"""The reach pass, offline: its frozen queue, three stages working through it, and the rule that no batch is paid
for twice. The money rules run on an ember-mode gateway over a mock transport and a temp ledger, as in
test_pipeline.py (the mock backend has no caps)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import httpx
import pytest

from eddie.pipeline import reach_phase as rp
from eddie.pipeline.calls import make_tag
from eddie.pipeline.forecast import forecast
from eddie.pipeline.orchestrator import RunOptions, StopRun, audit, batch_key, phase_spend_nano, run
from eddie.pipeline.select import open_cone
from tests.test_pipeline import FakeEmber, built, live, quiet, rows, world  # noqa: F401 (built and world are fixtures)

pytestmark = pytest.mark.slow

SIZE = 3  # the synthetic tree is small
FAR = 60


@pytest.fixture
def ringed(world):  # noqa: F811
    """The synthetic cone reaches only three declarations from Main. Give every other live one a ring too, so
    that a queue has batches of several declarations."""
    data, runner = world
    con = sqlite3.connect(data / "index" / "eddie_cone.sqlite")
    con.execute("UPDATE decl_metrics SET depth = 1 + (decl_id % 3) WHERE live = 1 AND is_root = 0 AND depth < 1")
    con.commit()
    con.close()
    return data, runner


def cone_of(data):
    return open_cone(data / "index" / "eddie_cone.sqlite", data / "index" / "eddie_index.sqlite")


def test_the_queue_goes_ring_by_ring_heaviest_first_and_names_no_declaration_twice(ringed):
    data, _ = ringed
    con = cone_of(data)
    try:
        info = {int(r["id"]): r for r in con.execute(
            "SELECT d.id, d.full_name, m.live, m.is_root, m.depth, m.dom_mass, p.slug FROM decl_metrics m "
            "JOIN idx.decls d ON d.id = m.decl_id LEFT JOIN pillars p ON p.id = m.pillar_id")}
        queue = rp.build_queue(con, set(), size=SIZE, max_steps=FAR)
        again = rp.build_queue(con, set(), size=SIZE, max_steps=FAR)
        skipped = info[queue[0].ids[0]]["full_name"]
        fewer = rp.build_queue(con, {skipped}, size=SIZE, max_steps=FAR)
        nearest = rp.build_queue(con, set(), size=SIZE, max_steps=min(b.step for b in queue))
        refs = rp.refs_for(con, queue[0])
        assert rp.key_for(queue[0]) == batch_key(queue[0].slug, refs)  # the step key the pipeline will use
        with pytest.raises(rp.QueueError):  # other names behind the same ids: the index was rebuilt under the queue
            rp.refs_for(con, replace(queue[0], check="0" * 12))
    finally:
        con.close()
    assert queue and queue == again  # the same cone and the same readings give the same queue
    ids = [i for b in queue for i in b.ids]
    names = [info[i]["full_name"] for i in ids]
    assert len(ids) == len(set(ids)) and len(names) == len(set(names))
    for b in queue:
        assert 1 <= len(b.ids) <= SIZE and b.check == rp.names_check([info[i]["full_name"] for i in b.ids])
        for i in b.ids:  # live, not one of Main's final theorems, in this ring and in this chapter
            assert info[i]["live"] and not info[i]["is_root"] and info[i]["depth"] == b.step and info[i]["slug"] == b.slug
    assert [b.step for b in queue] == sorted(b.step for b in queue)  # nearest to Main first
    for step in {b.step for b in queue}:
        tops = [int(info[b.ids[0]]["dom_mass"] or 0) for b in queue if b.step == step]
        assert tops == sorted(tops, reverse=True)  # inside a ring the heaviest batch goes first
    wanted = {r["full_name"] for r in info.values() if r["live"] and not r["is_root"] and r["depth"] >= 1 and r["full_name"]}
    assert set(names) == wanted  # nothing live and reachable is left out
    assert skipped not in {info[i]["full_name"] for b in fewer for i in b.ids}  # what Ember has read is not planned
    assert nearest and {b.step for b in nearest} == {min(b.step for b in queue)}
    raw = rp.encode(queue, size=SIZE, max_steps=FAR, created_at=1.0)
    assert raw == rp.encode(again, size=SIZE, max_steps=FAR, created_at=1.0)  # and the same bytes


class FakePaid:
    """The ledger's rows by call slot, and the call ids the journal holds."""

    backend = "ember"

    def __init__(self) -> None:
        self.calls: dict[str, list[dict]] = {}
        self.journal: set[str] = set()

    def bill(self, key: str, phase: str, attempt: int, state: str = "settled", *, journaled: bool = False) -> None:
        slot = f"{key}:call"
        call_id = f"{phase}-{key}-{attempt}"
        self.calls.setdefault(slot, []).append({"id": call_id, "tag": make_tag(phase, slot, attempt), "state": state,
                                                "backend": "ember"})
        if journaled:
            self.journal.add(call_id)

    def rows(self, slot_key: str, attempts: int) -> list[dict]:
        return list(self.calls.get(slot_key, []))

    def journaled(self, call_id: str) -> bool:
        return call_id in self.journal


def test_the_ledger_decides_what_a_process_may_send():
    paid, steps = FakePaid(), {}

    def batch(n: int, size: int = 1) -> rp.Batch:
        return rp.Batch(3, "ch", tuple(range(10 * n, 10 * n + size)), "x")

    def mark(b_or_key, step: str | None, slot: str | None, attempts: int = 0, phase: str = "reach-1") -> str:
        key = b_or_key if isinstance(b_or_key, str) else rp.key_for(b_or_key)
        if step:
            steps[key] = {"status": step, "attempts": 0, "phase": phase}
        if slot:
            steps[f"{key}:call"] = {"status": slot, "attempts": attempts, "phase": phase}
        return key

    b = [batch(n, 2 if n in (3, 11, 13) else 1) for n in range(14)]
    mark(b[0], "done", "done", 1)  # 0: stored
    # 1: never met
    mark(b[2], "pending", "pending", 0)  # 2: refused at a cap under another stage: never sent
    paid.bill(mark(b[3], "failed", "failed", 1), "reach-1", 0)  # 3: paid, unusable: only its halves may go
    paid.bill(mark(rp.key_of("ch", b[3].ids[:1]), "failed", "failed", 1), "reach-1", 0)  # its first half was paid too
    paid.bill(mark(b[4], "pending", "running", 1), "reach-2", 0, journaled=True)  # 4: this stage paid, then died
    paid.bill(mark(b[5], "pending", "running", 1), "reach-1", 0, journaled=True)  # 5: another stage paid
    paid.bill(mark(b[6], "pending", "done", 1), "reach-2", 0)  # 6: this stage paid, the journal has no answer
    paid.bill(mark(b[7], "failed", "running", 1), "reach-1", 0, "released")  # 7: sent, never billed (a 429)
    for attempt in range(3):  # 8: three times unbilled is enough
        paid.bill(mark(b[8], "failed", "running", 3), "reach-1", attempt, "released")
    paid.bill(mark(b[9], "pending", "running", 1), "reach-1", 0, "dispatched")  # 9: still in flight in the ledger
    mark(b[10], "pending", "running", 1)  # 10: killed before the call reached the ledger
    mark(b[11], "done", "done", 1)  # 11: stored, but the reply left its second declaration out
    paid.bill(mark(b[12], "failed", "running", 1), "reach-2", 0, "orphan_charged")  # 12: a 5xx, charged, no answer
    mark(b[13], "done", "done", 1)  # 13: stored; the re-ask for what it left out is stored too, and found nothing
    mark(rp.key_of("ch", b[13].ids[1:]), "done", "done", 1)
    read = {b[0].ids[0], b[11].ids[0], b[13].ids[0]}

    states = [rp.state_of(rp.key_for(x), steps, "reach-2", paid) for x in b]
    assert states == ["done", "send", "send", "split", "read-back", "parked", "parked", "retry", "parked", "busy", "retry",
                      "done", "parked", "done"]
    assert rp.state_of(rp.key_for(b[5]), steps, "reach-1", paid) == "read-back"  # the stage that paid can read it back
    assert rp.state_of(rp.key_for(b[5]), steps, None, paid) == "read-back"  # (and the status report says some stage can)

    got = rp.pick(b, steps, "reach-2", paid, read)
    sent = [(i.ids, i.depth, i.state) for i in got.todo]
    assert sent == [(b[1].ids, 0, "send"), (b[2].ids, 0, "send"), (b[3].ids[1:], 1, "send"), (b[4].ids, 0, "read-back"),
                    (b[7].ids, 0, "retry"), (b[10].ids, 0, "retry"), (b[11].ids[1:], 1, "send")]
    assert (got.done, got.retry, got.recover, got.follow_ups, got.busy) == (3, 2, 1, 2, 1)
    assert got.parked == 5  # the paid half of 3, then 5, 6, 8 and 12
    assert got.unread == 1 + 1 + 1 + 1 + 1 + 1  # that half, 5, 6, 8, 12, and what 13's replies left out twice
    assert [i.ids for i in rp.pick(b, steps, "reach-2", paid, read, limit=3).todo] == [b[1].ids, b[2].ids]  # a position


def test_three_stages_work_through_one_queue_and_every_batch_is_paid_once(ringed):
    data, runner = ringed
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    info = rp.plan(settings, size=SIZE, max_steps=FAR)
    total = info["batches"]
    assert total >= 6 and any(len(b.ids) > 1 for b in rp.load_queue(rp.queue_path(settings.data_dir))[2]) and info["declarations"] == sum(r["declarations"] for r in info["rings"].values())
    with pytest.raises(rp.QueueError):
        rp.plan(settings, size=SIZE, max_steps=FAR)  # the queue is written once
    assert forecast(settings, RunOptions(phase="reach-1")).lines["R1.triage"].calls == total

    def go(phase, **kw):
        return run(settings, RunOptions(phase=phase, concurrency=3, **kw), sandbox=runner, gateway_factory=factory, log=quiet)

    first = go("reach-1", reach_limit=2)
    assert first.stopped is None and first.calls == 2
    assert first.steps.keys() == {"call", "triage"}  # glosses only: no figure, no critic, no arbiter, no chapter
    second = go("reach-2")  # the next stage goes on from where the queue stands
    assert second.stopped is None and second.calls == total - 2
    assert go("reach-3").calls == 0 and go("reach-1").calls == 0
    tags = rows(settings.ledger_path, "SELECT tag FROM calls WHERE state = 'settled'")
    assert len(tags) == len(set(tags)) == len(fake.bodies) == total
    assert {r[0] for r in rows(settings.ledger_path, "SELECT DISTINCT region FROM calls")} == {"R1.triage"}
    spent = [phase_spend_nano(settings.ledger_path, ph) for ph in rp.REACH_PHASES]
    assert spent[0] > 0 and spent[1] > 0 and spent[2] == 0  # each stage is billed under its own name
    state = rp.status(settings)
    assert state["read"] == state["planned"] == info["declarations"]
    assert all(r["done"] == r["batches"] and not r["parked"] and not r["left_out"] for r in state["rings"].values())
    assert audit(settings) == []
    assert forecast(settings, RunOptions(phase="reach-3")).lines.get("R1.triage") is None  # nothing left to send
    with pytest.raises(rp.QueueError):
        rp.plan(settings, size=2, max_steps=FAR, replace=True)  # its batches are step keys now
    with pytest.raises(StopRun):  # an unknown stage never reaches another pipeline
        run(settings, RunOptions(phase="reach-4"), sandbox=runner, gateway_factory=factory, log=quiet)
    assert len(fake.bodies) == total


def test_a_cap_stop_with_calls_in_flight_is_clean_and_the_resume_pays_nothing_twice(ringed):
    data, runner = ringed
    fake = FakeEmber()
    tight, factory = live(fake, EDDIE_DATA_DIR=data, EDDIE_RUN_CAP_USD="0.003")  # room for one hold at a time
    total = rp.plan(tight, size=SIZE, max_steps=FAR)["batches"]
    first = run(tight, RunOptions(phase="reach-1", concurrency=3), sandbox=runner, gateway_factory=factory, log=quiet)
    assert first.stopped and not first.hard and first.stop_kind == "budget:run" and first.exit_code == 3
    assert 1 <= first.calls < total
    db = data / "state" / "eddie_artifacts.sqlite"
    # a batch refused at the cap was never sent: its slot counts no attempt, and nothing is in flight
    assert rows(db, "SELECT COUNT(*) FROM pipeline_steps WHERE kind = 'call' AND attempts > 0")[0][0] == first.calls
    assert rows(tight.ledger_path, "SELECT COUNT(*) FROM calls WHERE state IN ('reserved', 'dispatched')")[0][0] == 0
    roomy, factory = live(fake, EDDIE_DATA_DIR=data, EDDIE_RUN_CAP_USD="0.10")
    second = run(roomy, RunOptions(phase="reach-2", concurrency=3), sandbox=runner, gateway_factory=factory, log=quiet)
    assert second.stopped is None and first.calls + second.calls == total == len(fake.bodies)
    tags = rows(roomy.ledger_path, "SELECT tag FROM calls WHERE state = 'settled'")
    assert len(tags) == len(set(tags)) == total
    assert rows(db, "SELECT MAX(attempts) FROM pipeline_steps WHERE kind = 'call'")[0][0] == 1
    assert audit(roomy) == []


def test_an_unusable_reply_is_paid_for_once_and_a_changed_queue_is_refused(ringed):
    data, runner = ringed

    broken = {"left": 2}

    def break_two(body, n):
        # the first batch of two or more declarations comes back unusable, and so does the first of its halves
        if broken["left"] == 1 or (broken["left"] == 2 and "[d2]" in json.dumps(body)):
            broken["left"] -= 1
            return httpx.Response(200, json={
                "id": f"resp_bad{n}", "object": "response", "model": body["model"], "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "not json"}]}],
                "usage": {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5,
                          "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}})
        return None

    fake = FakeEmber(break_two)
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    info = rp.plan(settings, size=SIZE, max_steps=FAR)

    def go(phase):
        return run(settings, RunOptions(phase=phase, concurrency=1), sandbox=runner, gateway_factory=factory, log=quiet)

    first = go("reach-1")
    assert first.stopped is None and first.calls == info["batches"] + 2  # the batch, its two halves, then the rest
    sent = len(fake.bodies)
    after = rp.status(settings)
    assert sum(r["parked"] for r in after["rings"].values()) == 1  # the batch whose reply was unusable
    assert 0 < after["planned"] - after["read"] < SIZE  # only the half that failed too stays unread
    for phase in ("reach-1", "reach-2"):  # neither the same stage nor the next one pays for either of them again
        assert go(phase).calls == 0
    assert len(fake.bodies) == sent
    queue = rp.queue_path(settings.data_dir)
    _, _, batches = rp.load_queue(queue)
    queue.write_bytes(rp.encode(batches[1:], size=SIZE, max_steps=FAR))  # another queue under the same name
    refused = go("reach-3")
    assert refused.stopped and refused.hard and "queue changed" in refused.stopped and len(fake.bodies) == sent


def test_a_paid_reply_that_was_never_stored_is_read_back_by_the_stage_that_paid(ringed, monkeypatch):
    from eddie.state.artifacts import ArtifactStore

    data, runner = ringed
    fake = FakeEmber()
    settings, factory = live(fake, EDDIE_DATA_DIR=data)
    total = rp.plan(settings, size=SIZE, max_steps=FAR)["batches"]

    def go(phase):
        return run(settings, RunOptions(phase=phase, concurrency=1), sandbox=runner, gateway_factory=factory, log=quiet)

    def dies(self, *args, **kwargs):
        raise RuntimeError("the process died between the reply and the store")

    with monkeypatch.context() as m:
        m.setattr(ArtifactStore, "put_triage", dies)
        crashed = go("reach-1")
    assert crashed.stopped and crashed.hard and crashed.calls == 1 and len(fake.bodies) == 1  # every worker stopped
    assert rows(settings.ledger_path, "SELECT COUNT(*) FROM calls WHERE state IN ('reserved', 'dispatched')")[0][0] == 0
    other = go("reach-2")  # another stage cannot find reach-1's payment under its own tag: it leaves the batch alone
    assert other.stopped is None and other.calls == total - 1 and len(fake.bodies) == total
    assert sum(r["parked"] for r in rp.status(settings)["rings"].values()) == 1
    same = go("reach-1")  # the stage that paid reads the journaled answer back: no call
    assert same.stopped is None and same.calls == 0 and len(fake.bodies) == total
    state = rp.status(settings)
    assert state["read"] == state["planned"] and not any(r["parked"] for r in state["rings"].values())
    tags = rows(settings.ledger_path, "SELECT tag FROM calls WHERE state = 'settled'")
    assert len(tags) == len(set(tags)) == total
    assert audit(settings) == []
