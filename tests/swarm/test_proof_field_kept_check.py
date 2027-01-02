"""The fresh session check of named proof fields answers no once every write replaces or every write merges."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import proof_field_kept
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_refuted

pytestmark = pytest.mark.unit
Fields = dict[str, Any]


def replaces(task: Fields, op: Fields) -> Fields:
    return op["fields"]


def merges(task: Fields, op: Fields) -> Fields:
    return {**op["fields"], "proof": {**task["proof"], **op["fields"]["proof"]}}


@pytest.mark.feature("proof-field-kept")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["proof-field-kept"] is proof_field_kept.kept
    assert proof_field_kept.kept() is True


@pytest.mark.parametrize("rule", [replaces, merges])
@pytest.mark.feature("proof-field-kept")
def test_the_check_fails_once_the_rule_is_broken(rule: Callable[[Fields, Fields], Fields]) -> None:
    with patch.object(ledger_refuted, "merged", rule):
        assert proof_field_kept.kept() is False
