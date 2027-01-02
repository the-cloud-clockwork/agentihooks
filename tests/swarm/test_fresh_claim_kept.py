"""The registered check of a claim taken over during a pass fails once the reap ends its agent or ends nobody."""

from typing import Any

import pytest

from scripts.feature_checks import fresh_claim_kept
from scripts.swarm import fresh_proof
from scripts.tick.steps import agents

pytestmark = pytest.mark.unit


@pytest.mark.feature("fresh-claim-after-stopped-holder")
@pytest.mark.parametrize("guard", [None, False, True])
def test_the_registered_check_fails_once_the_guard_never_or_always_holds(
    monkeypatch: pytest.MonkeyPatch, guard: bool | None
) -> None:
    if guard is not None:

        def held(*_given: Any) -> bool:
            return guard

        monkeypatch.setattr(agents, "_claim_unwritten", held)
    assert fresh_proof.CHECKS["fresh-claim-after-stopped-holder"] is fresh_claim_kept.kept
    assert fresh_claim_kept.kept() is (guard is None)
