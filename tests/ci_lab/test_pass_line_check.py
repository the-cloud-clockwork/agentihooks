from contextlib import nullcontext

import pytest

from scripts.ci_lab import pass_times
from scripts.feature_checks import lab_pass_line
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-scheduler-slow-pass-line")
def test_the_registered_check_fails_once_the_line_loses_the_seconds_of_its_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["lab-pass-line-adds-up"]
    assert check is lab_pass_line.adds_up
    assert check()

    monkeypatch.setattr(pass_times, "part", lambda _: nullcontext())

    assert not check()
