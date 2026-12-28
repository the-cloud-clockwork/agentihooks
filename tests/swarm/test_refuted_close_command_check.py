"""The fresh session check of the refuted close command answers no once the command asks no judge or takes a landing."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import refuted_close_command
from scripts.swarm import done_gate, fresh_proof
from scripts.swarm.store import SwarmError

pytestmark = pytest.mark.unit


@pytest.mark.feature("refuted-close-command")
def test_the_registered_check_passes_on_the_installed_command() -> None:
    assert fresh_proof.CHECKS["refuted-close-command"] is refuted_close_command.asked
    assert refuted_close_command.asked() is True


def taken(ledger: Any, args: Any, task: dict[str, Any], proof: dict[str, str]) -> dict[str, Any]:
    return {**task, "proof": proof}


def refused(ledger: Any, args: Any, task: dict[str, Any], proof: dict[str, str]) -> dict[str, Any]:
    raise SwarmError("refused")


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize("rule", [taken, refused])
def test_the_check_fails_once_every_close_passes_or_none_does(rule: Any) -> None:
    with patch.object(done_gate, "proven", rule):
        assert refuted_close_command.asked() is False
