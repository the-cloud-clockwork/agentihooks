from collections.abc import Callable

import pytest

from scripts.feature_checks import codex_idle_look
from scripts.inbox.codex import Pump
from scripts.inbox.dispatch import Dispatcher
from scripts.inbox.look import Look
from scripts.swarm import fresh_proof


def registered() -> Callable[[], bool]:
    check = fresh_proof.CHECKS.get("codex-idle-look")
    assert check is not None
    assert check is codex_idle_look.asks_once
    return check


@pytest.mark.feature("codex-idle-look-asks-once")
def test_the_registered_check_exercises_the_installed_codex_pump() -> None:
    assert registered()() is True


@pytest.mark.feature("codex-idle-look-asks-once")
def test_the_check_refuses_an_extra_read_at_each_idle_look(monkeypatch: pytest.MonkeyPatch) -> None:
    step = Pump.step

    def noisy(pump: Pump) -> None:
        step(pump)
        pump.store.redis.hgetall("extra-idle-read")

    monkeypatch.setattr(Pump, "step", noisy)
    assert registered()() is False


@pytest.mark.feature("codex-idle-look-asks-once")
def test_the_check_refuses_looks_without_a_change_question(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Look, "news", lambda look: False)
    assert registered()() is False


@pytest.mark.feature("codex-idle-look-asks-once")
def test_the_check_refuses_mail_left_after_the_next_look(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Dispatcher, "reserve", lambda *args: [])
    assert registered()() is False
