import pytest

from scripts.ci_lab.scheduler import Scheduler
from scripts.feature_checks import lab_returned_class
from scripts.swarm import fresh_proof

CHECK = "lab-returned-unit-class"


@pytest.mark.feature("lab-reaped-unit-leases-next")
@pytest.mark.parametrize("read", [True, False], ids=["as it is", "the live grades are not read"])
def test_the_registered_check_fails_once_a_returned_unit_keeps_its_old_class(
    monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    if not read:
        monkeypatch.setattr(Scheduler, "_ranks", lambda self: {})
    assert lab_returned_class.in_the_class_that_needs_it() is read
    assert fresh_proof.CHECKS[CHECK] is lab_returned_class.in_the_class_that_needs_it
