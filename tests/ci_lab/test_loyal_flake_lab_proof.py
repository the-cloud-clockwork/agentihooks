import pytest

from tests.ci_lab.fail_once import fail_once


def test_a_planted_lab_flake_counts_once_in_two_budget_runs(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> None:
    fail_once(request.node.nodeid, tmp_path_factory.getbasetemp())
