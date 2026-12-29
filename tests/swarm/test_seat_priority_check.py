import pytest

from scripts import seat_priority
from scripts.feature_checks import seat_priority as check
from scripts.swarm import fresh_proof


@pytest.mark.feature("seat-priority-one-order")
def test_registered_priority_check_observes_the_six_policy_requirements() -> None:
    assert fresh_proof.CHECKS["seat-priority"]()


@pytest.mark.feature("seat-priority-one-order")
def test_priority_check_refutes_a_missing_class_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seat_priority, "rank", lambda *_: 3)
    assert not check.holds()
