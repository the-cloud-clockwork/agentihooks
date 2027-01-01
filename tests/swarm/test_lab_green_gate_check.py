"""The registered check of a green gate head's place fails once a later gate run takes that place or goes before it."""

from unittest.mock import patch

import pytest

from scripts.ci_lab import named_heads, webhooks
from scripts.feature_checks import lab_green_gate
from scripts.swarm import fresh_proof


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_the_green_gate_check_fails_once_the_green_end_is_unread_or_its_place_is_shared_or_goes_last() -> None:
    check = lab_green_gate.kept
    assert fresh_proof.CHECKS["lab-green-gate-head-graded-whole"] is check
    assert check()
    with patch.object(webhooks, "GREEN_JOB", "another job"):
        assert not check()
    with patch.object(named_heads, "hold_green", return_value=[]):
        assert not check()
    with patch.object(named_heads, "waits_behind", lambda names, name, repo: name != named_heads.field(repo)):
        assert not check()
