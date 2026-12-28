import re
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import ci_only_sources, done_gate, fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "tests-only-fix-closes"
SCRIPT_ANYWHERE = re.compile(r"[\w./-]+\.(?:py|sh)\b")


def _every_import_known(*args: Any) -> set[str]:
    return set()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_registered_check_passes_and_asks_github_nothing() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.connect", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_commit_of_another_task_on_the_same_issue_counts() -> None:
    with patch.object(tests_only_proof, "_owns", done_gate.names_task):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_name_that_only_starts_like_a_script_counts() -> None:
    with patch.object(ci_only_sources, "PATH", SCRIPT_ANYWHERE):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_computed_import_is_let_through() -> None:
    with patch.object(ci_only_sources.Sources, "loads", _every_import_known):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.parametrize("answer", ["", None, "refused"])
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_every_landing_gets_one_answer(answer: str | None) -> None:
    with patch.object(tests_only_proof, "require", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_run_counts_without_the_changed_tests() -> None:
    with patch.object(tests_only_proof, "_executed", return_value=True):
        assert fresh_proof.CHECKS[NAME]() is False
