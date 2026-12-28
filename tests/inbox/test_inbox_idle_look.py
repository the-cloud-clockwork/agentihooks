"""The fresh session check that an idle look of the inbox channel asks one question."""

from collections.abc import Iterable
from typing import Any

import pytest

from scripts.feature_checks import inbox_idle_look
from scripts.inbox import channel
from scripts.inbox.look import Look
from scripts.swarm import fresh_proof


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_the_registered_check_passes_on_the_installed_loop() -> None:
    assert fresh_proof.CHECKS["inbox-idle-look"] is inbox_idle_look.asks_once
    assert inbox_idle_look.asks_once() is True


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_the_check_fails_when_every_look_reads_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def forgets(look: Look, waited: bool, held: Iterable[str], pause_s: float) -> None:
        return None

    monkeypatch.setattr(Look, "read", forgets)
    assert inbox_idle_look.asks_once() is False


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_the_check_fails_when_a_missed_ring_leaves_the_message_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    news = Look.news
    looks: list[int] = []

    def deaf(look: Look) -> bool:
        looks.append(1)
        return news(look) and len(looks) < inbox_idle_look.SETTLED

    monkeypatch.setattr(Look, "news", deaf)
    monkeypatch.setattr(inbox_idle_look, "LIMIT_S", 0.5)
    assert inbox_idle_look.asks_once() is False


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_the_check_fails_on_a_loop_that_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def everything(store: Any, me: str) -> None:
        return None

    monkeypatch.setattr(channel, "look_for", everything)
    assert inbox_idle_look.asks_once() is False
