from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts import kept_steps
from scripts.ci_lab import head_steps
from scripts.feature_checks import gate_steps_kept
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _no_loss(*_: Any) -> str:
    return ""


def _no_steps(*_: Any) -> tuple[()]:
    return ()


@pytest.mark.feature("check-step-loss-is-named")
@pytest.mark.parametrize(
    ("owner", "name", "broken"),
    [(kept_steps, "_loss", _no_loss), (head_steps.Commit, "gates", _no_steps)],
    ids=["a-silenced-step-passes", "an-added-step-is-not-graded"],
)
def test_the_fresh_session_check_fails_once_a_step_passes_ungraded(
    owner: Any, name: str, broken: Callable[..., Any]
) -> None:
    assert fresh_proof.CHECKS["lab-gate-head-steps"] is gate_steps_kept.held
    assert gate_steps_kept.held() is True
    with patch.object(owner, name, broken):
        assert gate_steps_kept.held() is False
