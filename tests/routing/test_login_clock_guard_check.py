from collections.abc import Callable

import pytest

from scripts.feature_checks.registered.login_clock_leaves_used_slots import check
from scripts.routing import login_clock, login_clock_state

pytestmark = [pytest.mark.unit, pytest.mark.feature("login-clock-leaves-used-slots")]


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_the_fresh_check_uses_only_stand_in_readers() -> None:
    assert check()


@pytest.mark.parametrize("broken", ["holders", "proof", "clearance"])
@pytest.mark.feature("login-clock-leaves-used-slots")
def test_the_fresh_check_rejects_broken_guards(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    if broken == "holders":
        original: Callable[[float], list[int]] = login_clock.due

        def due(now: float) -> list[int]:
            found = original(now)
            return found or [1]

        monkeypatch.setattr(login_clock, "due", due)
    elif broken == "proof":
        monkeypatch.setattr(login_clock_state, "proven", lambda: True)
    else:
        monkeypatch.setattr(login_clock_state, "blocked", lambda number: False)
    assert not check()
