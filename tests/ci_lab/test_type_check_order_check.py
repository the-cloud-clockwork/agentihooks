import pytest

from scripts.ci_lab import queue
from scripts.feature_checks import lab_type_check_order
from scripts.swarm import fresh_proof

CHECK = "lab-type-check-leases-ahead"


@pytest.mark.feature("lab-type-check-leases-ahead")
@pytest.mark.parametrize(
    ("setting", "places"),
    [("", 0), ("LEAD", 0), ("LEAD", queue.BAND // 4), ("GATE", 0)],
    ids=["as it is", "type check waits its turn", "type check passes every unit", "release gate waits its turn"],
)
def test_the_registered_check_fails_once_the_lease_order_of_the_queue_is_lost(
    monkeypatch: pytest.MonkeyPatch, setting: str, places: int
) -> None:
    if setting:
        monkeypatch.setattr(queue, setting, places)
    assert lab_type_check_order.kept() is not bool(setting)
    assert fresh_proof.CHECKS[CHECK] is lab_type_check_order.kept
