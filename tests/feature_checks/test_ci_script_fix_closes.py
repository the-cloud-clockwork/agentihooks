from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import ci_script_close
from scripts.swarm import ci_only_sources, fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "ci-script-fix-closes"


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_registered_check_passes_and_asks_neither_github_nor_a_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.connect", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_a_skipped_step_counts_as_a_run() -> None:
    with patch.object(tests_only_proof, "_ran", return_value=True):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_a_script_something_else_names_is_let_through() -> None:
    named = ci_only_sources.Tree.names

    def blind(tree: ci_only_sources.Tree, target: str, where: str, text: str) -> bool:
        return not where.startswith("hooks/") and named(tree, target, where, text)

    with patch.object(ci_only_sources.Tree, "names", blind):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_a_child_folder_holds_its_parent() -> None:
    named = ci_only_sources.Tree.names

    def broad(tree: ci_only_sources.Tree, target: str, where: str, text: str) -> bool:
        return where == "service.py" or named(tree, target, where, text)

    with patch.object(ci_only_sources.Tree, "names", broad):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_a_real_root_listing_is_let_through() -> None:
    named = ci_only_sources.Tree.names

    def blind(tree: ci_only_sources.Tree, target: str, where: str, text: str) -> bool:
        return where != "service.py" and named(tree, target, where, text)

    with patch.object(ci_only_sources.Tree, "names", blind):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.parametrize("answer", ["", ci_only_sources.Held(ci_script_close.STARTED, "always")])
@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_every_landing_gets_one_answer(answer: Any) -> None:
    with patch.object(tests_only_proof, "scripts_shown", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False
