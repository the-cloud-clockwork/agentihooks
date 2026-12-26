import pytest

from scripts.ci_lab import pass_times
from scripts.feature_checks import lab_pass_line
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_registered_check_fails_once_the_line_hides_the_seconds_of_no_step(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lab-pass-line-adds-up"]
    assert check is lab_pass_line.adds_up
    assert check()

    monkeypatch.setattr(pass_times._Counts, "outermost", property(lambda _: 40.0, lambda _, __: None), raising=False)

    assert not check()
