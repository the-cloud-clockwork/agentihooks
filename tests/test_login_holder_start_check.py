import os

import pytest

from scripts import master_claude_login as login
from scripts.feature_checks import login_holder_start
from scripts.swarm import fresh_proof

PID = os.getpid()


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_the_registered_check_passes_on_the_landed_rule() -> None:
    assert fresh_proof.CHECKS["login-holder-pid-and-start"] is login_holder_start.told_apart
    assert login_holder_start.told_apart() is True


@pytest.mark.feature("master-login-holder-pid-and-start")
@pytest.mark.parametrize(
    "running",
    [
        {login_holder_start.SAME: PID, login_holder_start.OTHER: PID},
        {login_holder_start.OTHER: PID},
        {},
    ],
    ids=["pid alone", "wrong holder kept", "every holder dead"],
)
def test_the_registered_check_fails_once_the_rule_is_gone(
    monkeypatch: pytest.MonkeyPatch, running: dict[str, int]
) -> None:
    monkeypatch.setattr(login, "_running", lambda *_: running)
    assert login_holder_start.told_apart() is False


@pytest.mark.feature("master-login-holder-pid-and-start")
def test_the_registered_check_fails_when_no_start_time_can_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.proc.start_time", lambda *_: None)
    assert login_holder_start.told_apart() is False
