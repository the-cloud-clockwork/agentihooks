"""The fresh session check of the refuted cause hold answers no once a fix starts on it or every task waits."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import refuted_cause_holds_fix
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import task_dependencies

pytestmark = pytest.mark.unit


def none_held(task: dict[str, Any], rows: dict[str, Any]) -> list[str]:
    return []


def all_held(task: dict[str, Any], rows: dict[str, Any]) -> list[str]:
    return list(task["depends_on"])


@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["refuted-cause-holds-fix"] is refuted_cause_holds_fix.held
    assert refuted_cause_holds_fix.held() is True


@pytest.mark.parametrize("rule", [none_held, all_held])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_check_fails_once_the_rule_is_broken(rule: Any) -> None:
    with patch.object(task_dependencies, "refuted", rule):
        assert refuted_cause_holds_fix.held() is False
