"""Guards beside the batch cap: one paid gateway per process, and a phase's spend that cannot be read is an
error, never "$0 spent"."""

from __future__ import annotations

import sqlite3

import pytest

from eddie.llm import gateway
from eddie.llm.errors import LedgerIntegrityError, LiveEmberDisabledError
from eddie.pipeline import orchestrator
from eddie.pipeline.orchestrator import phase_spend_nano
from eddie.state.artifacts import ArtifactStore


def test_one_live_gateway_per_process(monkeypatch):
    monkeypatch.setattr(gateway, "_LIVE_GATEWAYS", 0)
    gateway.claim_live_process()
    with pytest.raises(LiveEmberDisabledError):
        gateway.claim_live_process()  # a second gateway would start a second run with a batch cap of its own


def test_phase_spend_fails_closed(tmp_path, monkeypatch):
    assert phase_spend_nano(tmp_path / "absent.sqlite", "links") == 0  # no ledger at all: nothing was spent
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    assert phase_spend_nano(empty, "links") == 0  # a ledger file with no calls table yet

    class Locked:
        def execute(self, *_):
            raise sqlite3.OperationalError("database is locked")

        def close(self):
            pass

    monkeypatch.setattr(orchestrator.sqlite3, "connect", lambda *a, **k: Locked())
    with pytest.raises(LedgerIntegrityError):
        phase_spend_nano(empty, "links")  # unreadable must never read as "this phase has spent nothing"


def test_an_attempt_that_was_never_sent_can_be_taken_back(tmp_path):
    store = ArtifactStore(tmp_path / "a.sqlite")
    store.ensure_step(phase="book-v4", step_key="slot", tag="t", kind="call", source="ember")
    store.mark_step("slot", "running", bump_attempt=True)
    assert store.step("slot")["attempts"] == 1
    assert store.unbump_attempt("slot", 2, "pending") is False  # compare-and-swap: only the bump just made
    assert store.unbump_attempt("slot", 1, "pending") is True
    row = store.step("slot")
    assert (row["attempts"], row["status"]) == (0, "pending")
    assert store.unbump_attempt("slot", 0, "pending") is False  # never below zero
