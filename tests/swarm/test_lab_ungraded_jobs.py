from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import release_gate
from scripts.feature_checks import lab_ungraded_jobs
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _silent(*_: Any) -> tuple[str, str]:
    return "", ""


def _everything_left(*_: Any) -> frozenset[str]:
    return frozenset({"sonar"})


@pytest.mark.feature("lab-names-what-it-did-not-grade-check")
@pytest.mark.parametrize(
    ("name", "broken"),
    [("not_graded", _silent), ("left_to_gate_run", _everything_left)],
    ids=["the-check-passes-over-the-job", "the-lab-decides-without-it"],
)
def test_the_fresh_session_check_fails_once_an_ungraded_job_is_passed_over(
    name: str, broken: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert fresh_proof.CHECKS["lab-names-ungraded-jobs"] is lab_ungraded_jobs.named
    assert lab_ungraded_jobs.named() is True
    with patch.object(release_gate, name, broken):
        assert lab_ungraded_jobs.named() is False
    assert capsys.readouterr().out == ""
