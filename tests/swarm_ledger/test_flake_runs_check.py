from unittest.mock import patch

import pytest

from scripts.ci_budget import flakes
from scripts.feature_checks import flake_follow_up_names_its_runs
from scripts.swarm import fresh_proof


@pytest.mark.feature("flake-follow-up-names-its-runs")
def test_the_fresh_check_detects_missing_counted_attempts() -> None:
    check = fresh_proof.CHECKS["flake-follow-up-names-its-runs"]
    assert check is flake_follow_up_names_its_runs.check
    assert check()
    with patch.object(flakes, "evidence", return_value={"attempts": [], "omitted": 0}):
        assert not check()
