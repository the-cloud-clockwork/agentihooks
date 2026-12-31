from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "close-search-bounded"


@pytest.mark.feature("close-run-search-bounded")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("close-run-search-bounded")
def test_the_check_fails_when_older_runs_are_searched() -> None:
    with patch.object(tests_only_proof, "_holds", return_value=True):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("close-run-search-bounded")
def test_the_check_fails_when_the_proof_outlasts_the_step_of_the_close() -> None:
    with patch.object(tests_only_proof, "PROOF_S", 1000):
        assert fresh_proof.CHECKS[NAME]() is False
