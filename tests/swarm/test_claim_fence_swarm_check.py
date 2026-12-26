"""The fresh session check of the claim fence answers no once the fence opens the claim without its swarm."""

import json
import os

import pytest

from hooks.context import claim_fence
from scripts.feature_checks import claim_fence_swarm
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
def test_the_registered_check_passes_on_the_fence_as_it_is() -> None:
    assert fresh_proof.CHECKS["claim-fence-own-swarm"] is claim_fence_swarm.told
    assert claim_fence_swarm.told() is True


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
def test_the_check_fails_once_the_claim_is_opened_without_a_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    def rootwise(raw: str) -> bool | None:
        try:
            claim_fence.open_bus(claim_fence.BusConfig()).state("spoke-work").get(json.loads(raw)["key"])
        except PermissionError:
            return None
        return True

    monkeypatch.setattr(claim_fence, "owned", rootwise)
    assert claim_fence_swarm.told() is False


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
def test_the_check_fails_once_a_claim_taken_over_counts_as_held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claim_fence, "owned", lambda raw: os.environ[claim_fence.SWARM] == claim_fence_swarm.SLUG)
    assert claim_fence_swarm.told() is False
