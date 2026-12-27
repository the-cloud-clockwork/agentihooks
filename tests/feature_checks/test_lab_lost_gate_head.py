"""The fresh session check that the CI lab takes in a gate head whose event it never received."""

import pytest

from scripts.ci_lab import reconciliation
from scripts.ci_lab.webhooks import HeadEvent
from scripts.feature_checks import lab_lost_gate_head
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_the_registered_check_holds_on_the_search_as_it_is() -> None:
    assert fresh_proof.CHECKS["lab-gate-head-without-delivery"] is lab_lost_gate_head.found
    assert lab_lost_gate_head.found() is True


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_the_check_fails_once_gate_runs_are_not_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    def none(*_: object) -> reconciliation.Found:
        return [], []

    monkeypatch.setattr(reconciliation, "gates", none)
    assert lab_lost_gate_head.found() is False


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_the_check_fails_once_the_dev_grade_of_a_head_counts_as_its_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    def head(event: HeadEvent) -> str:
        return event.head

    monkeypatch.setattr(reconciliation, "known_as", head)
    assert lab_lost_gate_head.found() is False


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_the_check_fails_once_a_young_run_counts_as_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reconciliation, "ASKED_MS", 0)
    assert lab_lost_gate_head.found() is False
