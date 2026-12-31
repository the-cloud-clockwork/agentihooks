import pytest

from scripts import terminate_agent
from scripts.feature_checks import plain_home_session
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_the_registered_check_passes_on_the_plain_home() -> None:
    assert fresh_proof.CHECKS["plain-home-session"] is plain_home_session.free
    assert plain_home_session.free()


@pytest.mark.feature("login-clock-leaves-used-slots")
@pytest.mark.parametrize("answer", [None, ("", "", "")])
def test_the_registered_check_fails_once_unreadable_and_not_named_are_one(
    monkeypatch: pytest.MonkeyPatch, answer: tuple[str, ...] | None
) -> None:
    def read(pid: int, keys: tuple[str, ...]) -> tuple[str, ...] | None:
        return answer

    monkeypatch.setattr(terminate_agent, "read_environ", read)
    assert not plain_home_session.free()
