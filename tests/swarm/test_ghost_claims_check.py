from unittest.mock import patch

import pytest

from scripts.feature_checks import ghost_claims
from scripts.swarm import fresh_proof


@pytest.mark.feature("hive-drain-settle-releases-ghosts")
@pytest.mark.feature("tick-retires-dead-hosted-codex-pane")
def test_the_fresh_check_replays_both_ghost_claim_faults() -> None:
    assert fresh_proof.CHECKS["ghost-claims"] is ghost_claims.holds
    assert ghost_claims.holds()


@pytest.mark.parametrize("fault", ["member", "dead", "idle"])
@pytest.mark.feature("hive-drain-settle-releases-ghosts")
@pytest.mark.feature("tick-retires-dead-hosted-codex-pane")
def test_the_fresh_check_refuses_each_original_fault(fault: str) -> None:
    target, returned = {
        "member": ("scripts.hive.remove.release", ([], [])),
        "dead": ("scripts.tick.steps.agents._remote_gone_reason", ""),
        "idle": ("scripts.swarm.idle.verdict", "working"),
    }[fault]
    with patch(target, return_value=returned):
        assert not ghost_claims.holds()
