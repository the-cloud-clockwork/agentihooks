"""The live check of the lab flake feed answers no once a lab flake is lost on its way to the budget of the tick."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_budget import flakes as budget
from scripts.ci_lab import flakes, lease_api
from scripts.feature_checks import lab_flake_feed
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _unmerged(found: dict[str, Any], rows: list[dict[str, str]]) -> dict[str, Any]:
    return found


def _no_rows(objects: object, clock_ms: object) -> list[dict[str, str]]:
    return []


def _open(routes: object, authorization: object) -> bool:
    return True


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_the_lab_flake_check_fails_once_a_flake_is_not_exported_not_counted_or_handed_out_without_the_token() -> None:
    assert fresh_proof.CHECKS["lab-flakes-in-tick-budget"] is lab_flake_feed.counted
    assert lab_flake_feed.counted()
    for module, name, wrong in (
        (budget, "with_lab", _unmerged),
        (flakes, "week", _no_rows),
        (lease_api, "_authorised", _open),
    ):
        with patch.object(module, name, wrong):
            assert not lab_flake_feed.counted()


def _every_run(repo: str, branch: str, test: dict[str, Any], run: object) -> tuple[list[str], list[str]]:
    return test["runs"], []


@pytest.mark.feature("lab-flakes-before-repair-dropped")
def test_the_repaired_lab_flake_check_fails_once_an_old_lab_retry_counts_again() -> None:
    assert fresh_proof.CHECKS["lab-flakes-before-repair-dropped"] is lab_flake_feed.dated
    assert lab_flake_feed.dated()
    with patch.object(budget, "_since_fix", _every_run):
        assert not lab_flake_feed.dated()
