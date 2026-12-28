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


def as_is(refused: Exception, slug: str, sent: dict[str, Any]) -> Exception:
    return refused


def unheld(store: Any, args: Any, sent: dict[str, Any]) -> None:
    return None


def always(store: Any, args: Any, sent: dict[str, Any]) -> None:
    raise SwarmError("refused")


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize(
    ("name", "rule"), [("next_step", as_is), ("refuted_landing", unheld), ("refuted_landing", always)]
)
def test_the_check_fails_once_no_judge_is_named_or_the_landing_rule_is_broken(name: str, rule: Any) -> None:
    with patch.object(done_gate, name, rule):
        assert refuted_close_command.asked() is False
