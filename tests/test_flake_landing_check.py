"""The live check of a direct landing answers no once its retries are all counted or all dropped."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_budget import flakes
from scripts.feature_checks import flake_landing
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _all_counted(repo: str, branch: str, test: dict[str, Any], run: object) -> tuple[list[str], list[str]]:
    return test["runs"], []


def _all_dropped(repo: str, branch: str, test: dict[str, Any], run: object) -> tuple[list[str], list[str]]:
    return [], test["runs"]


@pytest.mark.feature("flake-budget-direct-landing-repair")
def test_the_direct_landing_check_fails_once_its_retries_are_all_counted_or_all_dropped() -> None:
    assert fresh_proof.CHECKS["direct-landing-ends-flake"] is flake_landing.settled
    assert flake_landing.settled()
    for wrong in (_all_counted, _all_dropped):
        with patch.object(flakes, "_since_fix", wrong):
            assert not flake_landing.settled()
