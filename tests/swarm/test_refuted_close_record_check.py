"""The fresh session check of refuted closes answers no once the ledger takes any judge or names none."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import refuted_close_record
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_refuted

pytestmark = pytest.mark.unit
Fields = dict[str, Any]


def any_judge(task: Fields, fields: Fields) -> tuple[Fields, str]:
    return {**fields, "proof": {**fields["proof"], "judged_by": task["comments"][0]["by"]}}, ""


def as_sent(task: Fields, fields: Fields) -> tuple[Fields, str]:
    return fields, ""


def all_refused(task: Fields, fields: Fields) -> tuple[Fields, str]:
    return fields, "refused"


@pytest.mark.feature("refuted-close-needs-judge")
def test_the_registered_check_passes_on_the_installed_ledger() -> None:
    assert fresh_proof.CHECKS["refuted-close-record"] is refuted_close_record.recorded
    assert refuted_close_record.recorded() is True


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("rule", [any_judge, as_sent, all_refused])
def test_the_check_fails_once_the_rule_is_broken(rule: Callable[..., tuple[Fields, str]]) -> None:
    with patch.object(ledger_refuted, "settled", rule):
        assert refuted_close_record.recorded() is False
