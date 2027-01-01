from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import ci_only_sources, fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit
NAME = "ci-unreachable-close"


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_dedicated_check_passes_without_external_reads() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.connect", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_rejects_waiting_for_an_unreachable_job() -> None:
    with patch.object(ci_only_sources, "_starts_on", return_value=True):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_rejects_an_unnamed_omission() -> None:
    with patch.object(tests_only_proof, "_left_out", return_value=[]):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_rejects_unproven_reachable_jobs() -> None:
    with patch.object(tests_only_proof, "_unrun", return_value=set()):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_rejects_accepting_only_unreachable_jobs() -> None:
    changed = tests_only_proof._changed

    def accept(*args: Any, **kwargs: Any) -> Any:
        answer = changed(*args, **kwargs)
        return (set(), {}) if isinstance(answer, ci_only_sources.Held) else answer

    with patch.object(tests_only_proof, "_changed", accept):
        assert fresh_proof.CHECKS[NAME]() is False
