"""The registered check of a red whole grade fails once a superseded red grade is left out or a cut short one counts."""

from unittest.mock import patch

import pytest

from scripts.ci_lab import github_gate
from scripts.feature_checks import red_whole_grade
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("red-whole-grade-refuses-promotion")
def test_the_red_whole_grade_check_fails_once_a_red_one_is_left_out_or_a_cut_short_one_counts() -> None:
    check = red_whole_grade.refused
    assert fresh_proof.CHECKS["red-whole-grade-refuses-promotion"] is check
    assert check()
    for counted in ({"success"}, {"success", "failure", "cancelled"}, {"success", "failure", "neutral"}):
        with patch.object(github_gate, "VERDICTS", frozenset(counted)):
            assert not check()
