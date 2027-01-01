from functools import partial
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import tests_only_close
from scripts.swarm import ci_only_sources, done_gate, fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "tests-only-fix-closes"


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
    with patch.object(tests_only_proof, "_owns", partial(done_gate.names_task, repository="https://github.com/o/r")):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_name_that_only_starts_like_a_script_counts() -> None:
    with patch.object(ci_only_sources, "WORD", ""):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_a_computed_import_is_let_through() -> None:
    with patch.object(ci_only_sources.Tree, "_folder_named", return_value=False):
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


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_the_check_fails_when_an_older_green_run_counts_without_the_changed_tests() -> None:
    executed = tests_only_proof._executed

    def older_counts(repo: str, run: dict[str, Any], *rest: Any) -> bool:
        return run["head_sha"] == tests_only_close.LANDED or executed(repo, run, *rest)

    with patch.object(tests_only_proof, "_executed", older_counts):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_fails_when_a_changed_job_counts_without_a_green_run() -> None:
    with patch.object(tests_only_proof, "_unrun", return_value=set[str]()):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
@pytest.mark.parametrize(
    "answer", [{}, ci_only_sources.Held(tests_only_close.WORKFLOW, "always")], ids=["unseen", "held"]
)
def test_the_check_fails_when_the_changed_job_is_not_seen(
    answer: ci_only_sources.Placed | ci_only_sources.Held,
) -> None:
    with patch.object(ci_only_sources.Tree, "changed", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-only-fix-closes-on-its-jobs")
def test_the_check_fails_when_a_job_only_the_merge_queue_starts_is_waited_for() -> None:
    with patch.object(ci_only_sources, "EVENTS", ("merge_group",)):
        assert fresh_proof.CHECKS[NAME]() is False
