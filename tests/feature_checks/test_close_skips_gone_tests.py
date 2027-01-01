from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "close-skips-gone-tests"
CHANGED = tests_only_proof._changed
GONE = "tests/test_gone.py"


@pytest.mark.feature("close-skips-gone-tests")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("close-skips-gone-tests")
@pytest.mark.parametrize("asked", [True, False], ids=["always asked for", "never asked for"])
def test_the_check_fails_on_a_judge_that_reads_no_history(asked: bool) -> None:
    def planted(*args: Any) -> Any:
        found = CHANGED(*args)
        if isinstance(found, tests_only_proof.Held):
            return found
        tests, placed = found
        return (tests | {GONE} if asked else tests - {GONE}), placed

    with patch.object(tests_only_proof, "_changed", planted):
        assert fresh_proof.CHECKS[NAME]() is False
