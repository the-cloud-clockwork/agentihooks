import subprocess
from typing import Any

import pytest

from scripts.feature_checks import session_start_reports_later
from scripts.swarm import fresh_proof

NAME = "session-start-reports-later"
WAITS = "import hooks._async as a; a.fork_and_call = lambda job, *given, **_: job(*given); "
LOSES = "import hooks._async as a; a.fork_and_call = lambda *_, **__: None; "


@pytest.mark.wall_clock
@pytest.mark.feature("session-start-background-reports")
def test_the_fresh_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS[NAME] is session_start_reports_later.returns_first
    assert session_start_reports_later.returns_first()


@pytest.mark.wall_clock
@pytest.mark.feature("session-start-background-reports")
@pytest.mark.parametrize(
    ("fault", "ended_first"), [(WAITS, 2), (LOSES, 0)], ids=["the start runs the reports itself", "no report ever runs"]
)
def test_the_fresh_session_check_fails_on_a_broken_start(
    monkeypatch: pytest.MonkeyPatch, fault: str, ended_first: int
) -> None:
    codes: list[int] = []
    run = subprocess.run

    def spied(*args: Any, **kwargs: Any) -> Any:
        done = run(*args, **kwargs)
        codes.append(done.returncode)
        return done

    monkeypatch.setattr(subprocess, "run", spied)
    monkeypatch.setattr(session_start_reports_later, "CHILD", fault + session_start_reports_later.CHILD)
    monkeypatch.setattr(session_start_reports_later, "WAIT_S", 15.0)
    assert not session_start_reports_later.returns_first()
    assert codes == [ended_first]
