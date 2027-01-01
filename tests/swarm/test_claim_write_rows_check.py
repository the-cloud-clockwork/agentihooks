"""The fresh session check of the claim write answers no once a claim reads its phase's comments, every stamp or
the whole event log again, or every alert and operation record under the ledger lock."""

from typing import Any

import pytest

from scripts.feature_checks import claim_write_rows
from scripts.swarm import fresh_proof
from scripts.swarm_ledger.repository import events, refresh, rows, task_write
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

pytestmark = pytest.mark.unit


@pytest.mark.feature("ledger-claim-write-few-rows")
def test_the_registered_check_passes_on_the_claim_write_as_it_is() -> None:
    assert fresh_proof.CHECKS["claim-write-few-rows"] is claim_write_rows.few_rows
    assert claim_write_rows.few_rows() is True


@pytest.mark.feature("ledger-claim-write-few-rows")
def test_the_check_fails_once_a_claim_reads_its_phases_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_write, "UNTHREADED", rows.TABLES)
    assert claim_write_rows.steady() is False


@pytest.mark.feature("ledger-claim-write-few-rows")
def test_the_check_fails_once_a_claim_fetches_every_stamp_to_count_them(monkeypatch: pytest.MonkeyPatch) -> None:
    def every(connection: Any, slug: str, parent: str) -> int:
        return len(refresh.child_rows(connection, slug, parent))

    monkeypatch.setattr(task_write, "children", every)
    assert claim_write_rows.steady() is False


@pytest.mark.feature("ledger-claim-write-held-events")
def test_the_check_fails_once_a_claim_reads_the_whole_event_log(monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(repository: Any, connection: Any, slug: str) -> list[dict[str, object]]:
        return events.read_events(connection, slug)

    monkeypatch.setattr(SQLiteLedgerRepository, "event_log", whole)
    assert claim_write_rows.steady() is False


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_the_check_fails_once_a_claim_reads_every_alert_and_operation_under_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forgotten(connection: Any, slug: str, held: Any) -> None:
        return None

    monkeypatch.setattr(task_write, "caught_up", forgotten)
    assert claim_write_rows.steady() is False
