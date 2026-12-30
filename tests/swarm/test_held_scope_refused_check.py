"""The fresh session check of held scope answers no once the ledger refuses too little or too much."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import held_scope_refused
from scripts.swarm import delivery_scope, fresh_proof

pytestmark = pytest.mark.unit


def none_refused(task: dict[str, Any], fields: dict[str, Any], by: str) -> str:
    return ""


def all_refused(task: dict[str, Any], fields: dict[str, Any], by: str) -> str:
    return "refused"


def only_cleared(task: dict[str, Any], fields: dict[str, Any], by: str) -> str:
    return "refused" if fields.get("description") == " " else ""


def only_engineers(task: dict[str, Any], fields: dict[str, Any], by: str) -> str:
    return "refused" if "pending_scope" in fields and by.startswith("engineer@") else ""


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["held-scope-refused"] is held_scope_refused.refused
    assert held_scope_refused.refused() is True


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("rule", [none_refused, all_refused, only_cleared, only_engineers])
def test_the_check_fails_once_the_refusal_is_broken(rule: Callable[..., str]) -> None:
    with patch.object(delivery_scope, "scope_refusal", rule):
        assert held_scope_refused.refused() is False


def held_without_the_list(task: dict[str, Any], fields: dict[str, Any], by: str) -> dict[str, Any]:
    if "description" not in fields or "pending_scope" in fields:
        return fields
    return {"pending_scope": [*task["pending_scope"], fields["description"]]}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_check_fails_once_the_held_list_skips_the_hold() -> None:
    with patch.object(delivery_scope, "held_scope", held_without_the_list):
        assert held_scope_refused.refused() is False
