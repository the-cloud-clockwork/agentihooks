from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "page-only-fix-closes"


@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_registered_page_check_uses_no_live_github_or_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.connect", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.parametrize("answer", ["", None, "refused"])
@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_check_rejects_a_uniform_landing_answer(answer: str | None) -> None:
    with patch.object(tests_only_proof, "require", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_check_rejects_instruction_text_counted_as_a_page() -> None:
    with patch.object(tests_only_proof, "_page", side_effect=lambda path: path.endswith(".md")):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_check_rejects_tests_that_did_not_execute() -> None:
    with patch.object(tests_only_proof, "_executed", return_value=True):
        assert fresh_proof.CHECKS[NAME]() is False
