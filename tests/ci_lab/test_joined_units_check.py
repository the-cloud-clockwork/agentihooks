import pytest

from scripts.ci_lab import expand_tests
from scripts.feature_checks import lab_joined_units
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-scheduler-test-units")
def test_the_registered_check_fails_once_each_file_is_its_own_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-joins-small-test-files"]
    assert check is lab_joined_units.joined
    assert check()

    monkeypatch.setattr(expand_tests, "joined", lambda found, durations, target: found)

    assert not check()
