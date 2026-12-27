"""The fresh session check that a schedule reaches a quick seat whose handoff waits and its successor."""

from typing import Any

import pytest

from scripts.feature_checks import quick_cron_through_handoff
from scripts.quick import launch, tick
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("session-cron-block")
def test_the_registered_check_that_a_cron_passes_through_a_handoff_holds_on_this_build() -> None:
    assert fresh_proof.CHECKS["quick-cron-through-handoff"] is quick_cron_through_handoff.holds
    assert quick_cron_through_handoff.holds() is True


@pytest.mark.parametrize(
    ("module", "name", "answer"),
    [(tick, "_missed", False), (tick, "_missed", True), (launch, "_fired", [])],
    ids=["never-told-again", "told-every-round", "successor-not-told"],
)
@pytest.mark.feature("session-cron-block")
def test_the_check_fails_when_a_cron_is_lost_or_repeated_through_a_handoff(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, answer: object
) -> None:
    monkeypatch.setattr(module, name, lambda *_: answer)
    assert quick_cron_through_handoff.holds() is False
