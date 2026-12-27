"""The live check of the priorities sweep answers no once a write holds more operations than the ledger takes."""

import pytest

from scripts.feature_checks import priority_sweep_writes
from scripts.swarm import fresh_proof, ledger_client

pytestmark = pytest.mark.unit


@pytest.mark.feature("priorities-sweep-budget")
def test_the_registered_check_sees_every_stale_priority_cleared() -> None:
    assert fresh_proof.CHECKS["priorities-sweep-in-writes"] is priority_sweep_writes.every_one_cleared
    assert priority_sweep_writes.every_one_cleared()


@pytest.mark.feature("priorities-sweep-budget")
def test_the_registered_check_fails_once_a_write_is_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_client, "OPS_LIMIT", 101)
    assert not priority_sweep_writes.every_one_cleared()


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_the_registered_check_sees_the_sweep_go_past_a_refused_entry() -> None:
    assert fresh_proof.CHECKS["priorities-sweep-past-refusal"] is priority_sweep_writes.goes_past_a_refusal
    assert priority_sweep_writes.goes_past_a_refusal()


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_the_registered_check_fails_once_a_refused_entry_counts_as_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_client.LedgerClient, "clear_priorities", lambda *_: set[str]())
    assert not priority_sweep_writes.goes_past_a_refusal()
