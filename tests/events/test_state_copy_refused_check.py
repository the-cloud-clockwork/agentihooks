from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from scripts.events import nats
from scripts.feature_checks import state_copy_refusal
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

Ask = Callable[..., Awaitable[dict[str, Any]]]


def _unended(_refusals: nats.Refusals, ask: Ask) -> Ask:
    return ask


@pytest.mark.feature("fleet-state-copy")
def test_the_registered_check_holds_on_the_command_as_it_is() -> None:
    assert fresh_proof.CHECKS["state-copy-refusal"] is state_copy_refusal.holds
    assert state_copy_refusal.holds()


@pytest.mark.feature("fleet-state-copy")
def test_the_check_fails_once_the_command_asks_past_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats.Refusals, "ending", _unended)
    assert not state_copy_refusal.probe()
