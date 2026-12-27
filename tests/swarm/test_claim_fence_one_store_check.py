"""The fresh session check of the claim fence answers no once the fence opens the whole view of its swarm."""

from typing import Any

import pytest

from hooks.context import claim_fence
from scripts.events.nats import NatsBus
from scripts.feature_checks import claim_fence_one_store
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("claim-check-asks-only-for-the-claim")
def test_the_registered_check_passes_on_the_fence_as_it_is() -> None:
    assert fresh_proof.CHECKS["claim-check-asks-only-for-the-claim"] is claim_fence_one_store.told
    assert claim_fence_one_store.told() is True


@pytest.mark.feature("claim-check-asks-only-for-the-claim")
def test_the_check_fails_once_the_fence_opens_the_view_of_its_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    def view(bus: Any, swarm: str) -> Any:
        return bus.for_swarm(swarm).state(claim_fence.CLAIMS)

    monkeypatch.setattr(claim_fence, "claims", view)
    assert claim_fence_one_store.told() is False


@pytest.mark.feature("claim-check-asks-only-for-the-claim")
def test_the_check_fails_once_the_message_servers_bus_cannot_open_one_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(NatsBus, "swarm_state")
    assert claim_fence_one_store.told() is False
