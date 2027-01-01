"""The registered check of a green gate head's place fails once a later gate run takes that place or goes before it."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import named_heads, webhooks
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.waiting_heads import WAITING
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


@pytest.mark.feature("lab-green-gate-head-graded-whole")
def test_the_green_gate_check_fails_once_a_later_gate_run_clears_the_green_place() -> None:
    hold = named_heads.hold

    def clearing(engine: Any, request: GradeRequest, lane: str, now_ms: int) -> list[str]:
        if request.gate:
            for name in engine.client.hgetall(WAITING):
                engine.client.hdel(WAITING, name)
        return hold(engine, request, lane, now_ms)

    with patch.object(named_heads, "hold", clearing):
        assert not lab_green_gate.kept()
