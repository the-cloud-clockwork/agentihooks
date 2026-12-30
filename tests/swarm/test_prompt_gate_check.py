from unittest.mock import patch

import pytest

from hooks.prompt_budget import PromptBudget
from scripts.feature_checks import prompt_gate
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import storage


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_fresh_prompt_gate_check_is_registered_and_passes() -> None:
    check = fresh_proof.CHECKS.get("prompt-gate-bounded-timing")
    assert check is not None
    assert check is prompt_gate.bounded_timing
    assert check() is True


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_fresh_prompt_gate_check_rejects_lost_snapshot_and_missing_timing() -> None:
    check = fresh_proof.CHECKS.get("prompt-gate-bounded-timing")
    assert check is not None
    with patch.object(storage, "read_gate", return_value=None):
        assert check() is False
    with patch.object(PromptBudget, "report", return_value=None):
        assert check() is False
