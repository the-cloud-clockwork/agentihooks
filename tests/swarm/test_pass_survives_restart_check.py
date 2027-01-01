from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from scripts.events import nats_again
from scripts.feature_checks import pass_survives_restart
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("pass-survives-server-restart")
def test_the_registered_check_holds_on_the_bus_as_it_is() -> None:
    assert fresh_proof.CHECKS["pass-survives-server-restart"] is pass_survives_restart.asked_again
    assert pass_survives_restart.asked_again()


@pytest.mark.feature("pass-survives-server-restart")
def test_the_check_fails_once_a_read_is_asked_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    async def once(nc: Any, question: Callable[[], Awaitable[Any]], *_: Any) -> Any:
        return await question()

    monkeypatch.setattr(pass_survives_restart, "LIMIT_S", 0.3)
    monkeypatch.setattr(nats_again, "ask", once)
    assert not pass_survives_restart.asked_again()


@pytest.mark.feature("pass-survives-server-restart")
def test_the_check_fails_once_every_request_is_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats_again, "reads", lambda subject, prefix: True)
    assert not pass_survives_restart.asked_again()
