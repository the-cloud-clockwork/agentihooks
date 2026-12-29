"""The fresh session check of the plan trace answers no once the trace reads the whole ledger or misses a row."""

from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import trace_plan_reads_own_rows
from scripts.swarm import fresh_proof, trace_rows
from scripts.swarm.ledger_client import LedgerClient

pytestmark = pytest.mark.unit


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_the_registered_check_passes_on_the_trace_as_it_is() -> None:
    assert fresh_proof.CHECKS["trace-plan-reads-own-rows"] is trace_plan_reads_own_rows.holds
    assert trace_plan_reads_own_rows.holds() is True


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_the_check_fails_once_the_trace_reads_the_whole_ledger(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def whole(ledger: LedgerClient, slug: str, task_id: str) -> dict[str, Any]:
        found: dict[str, Any] = ledger.state(slug)  # pyright: ignore[reportUnknownMemberType]
        return found

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(trace_rows, "document", whole)
    assert trace_plan_reads_own_rows.traced() is False


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_the_check_fails_once_the_trace_misses_the_phase(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    document = trace_rows.document

    def phaseless(ledger: LedgerClient, slug: str, task_id: str) -> dict[str, Any]:
        return {**document(ledger, slug, task_id), "phases": []}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(trace_rows, "document", phaseless)
    assert trace_plan_reads_own_rows.traced() is False
