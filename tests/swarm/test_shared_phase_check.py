"""The fresh session check of a shared phase answers no once the ledger refuses its single repair or never asks."""

import pytest

from scripts.feature_checks import shared_phase_repair
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_tasks

pytestmark = pytest.mark.unit


@pytest.mark.feature("plan-shared-phase-single-repair")
def test_the_shared_phase_check_is_registered_and_holds_on_this_code() -> None:
    assert fresh_proof.CHECKS["shared-phase-single-repair"] is shared_phase_repair.holds
    assert shared_phase_repair.holds() is True


@pytest.mark.feature("plan-shared-phase-single-repair")
@pytest.mark.parametrize("refusal", ["phase p1 has a plan with slice anchors: one of first", ""])
def test_the_shared_phase_check_fails_once_every_phase_refuses_or_none_does(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    monkeypatch.setattr(ledger_tasks, "unsliced_refusal", lambda *_: refusal)
    assert shared_phase_repair.holds() is False
