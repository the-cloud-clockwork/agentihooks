"""The fresh session check of the claim check answers no once a check without an answer is not counted or waits for the
server's greeting."""

from collections.abc import Callable

import pytest

from hooks.context import claim_fence
from scripts.events.config import BusConfig
from scripts.feature_checks import claim_check_count
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("claim-check-answers-in-time")
def test_the_registered_check_passes_on_the_claim_check_as_it_is() -> None:
    assert fresh_proof.CHECKS["claim-check-answers-in-time"] is claim_check_count.told
    assert claim_check_count.told() is True


@pytest.mark.feature("claim-check-answers-in-time")
def test_the_check_fails_once_nothing_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(payload: dict[str, object]) -> None:
        return None

    monkeypatch.setattr(claim_fence, "count", silent)
    assert claim_check_count.told() is False


@pytest.mark.feature("claim-check-answers-in-time")
def test_the_check_fails_once_the_claim_check_waits_for_the_greeting(monkeypatch: pytest.MonkeyPatch) -> None:
    def waiting(config: BusConfig, opener: Callable[[BusConfig], object]) -> object:
        return opener(config)

    monkeypatch.setattr(claim_fence, "opened", waiting)
    assert claim_check_count.told() is False
