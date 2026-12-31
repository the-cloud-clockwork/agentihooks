from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "close-names-unread-proof"


@pytest.mark.feature("close-names-unread-proof")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("close-names-unread-proof")
@pytest.mark.parametrize(
    "answer", ["", None, "needs a green dev run that executed tests/test_probe.py before it closes"]
)
def test_the_check_fails_when_the_refusal_names_no_run(answer: str | None) -> None:
    with patch.object(tests_only_proof, "require", return_value=answer):
        assert fresh_proof.CHECKS[NAME]() is False
