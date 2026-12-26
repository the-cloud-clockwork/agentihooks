"""The fresh session check of the relay marks answers no once the ledger refuses too little or too much."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import comment_relay_marks, op_context_typed
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def none_refused(op: dict[str, Any]) -> None:
    return None


def only_the_relayer_refused(op: dict[str, Any]) -> None:
    if "relayed_by" in op:
        raise ValueError("only a relay carries relayed_by")


def all_refused(op: dict[str, Any]) -> None:
    raise ValueError("no comment is taken")


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["comment-relay-marks"] is comment_relay_marks.refused
    assert comment_relay_marks.refused() is True


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("rule", [none_refused, only_the_relayer_refused, all_refused])
def test_the_check_fails_once_the_refusal_is_broken(rule: Callable[[dict[str, Any]], None]) -> None:
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core

    with patch.object(ledger_core.ledger_relay, "refuse_marks", rule):
        assert comment_relay_marks.refused() is False
