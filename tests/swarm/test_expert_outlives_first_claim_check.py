"""The fresh session check of the terminal server's variables and the claim guard's lanes."""

from typing import Any

import pytest

from hooks.context import claim_fence
from scripts import herdr_host
from scripts.feature_checks import expert_outlives_first_claim
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("terminal-server-carries-no-agent")
def test_the_registered_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS["expert-outlives-first-claim"] is expert_outlives_first_claim.outlives
    assert expert_outlives_first_claim.outlives() is True


@pytest.mark.feature("terminal-server-carries-no-agent")
def test_the_check_fails_once_the_terminal_server_keeps_every_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(herdr_host, "server_environ", dict)
    assert expert_outlives_first_claim.outlives() is False


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
@pytest.mark.parametrize("lanes", [("eng", "ci", "review", "plan", "expert"), ()], ids=["expert asked", "none asked"])
def test_the_check_fails_once_the_guard_asks_the_wrong_lanes(monkeypatch: pytest.MonkeyPatch, lanes: Any) -> None:
    monkeypatch.setattr(claim_fence, "CLAIM_LANES", lanes)
    assert expert_outlives_first_claim.outlives() is False
