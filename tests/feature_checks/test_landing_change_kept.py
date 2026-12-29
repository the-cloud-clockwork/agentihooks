from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = pytest.mark.unit

NAME = "landing-change-kept"
JUDGED = tests_only_proof.require
Answer = str | tests_only_proof.Held | None


def _planted(name: Callable[[str, int], object]) -> Callable[..., Answer]:
    """A judge that keeps every answer, failed reads too, under the name it is given for a link and a call."""
    kept: dict[object, Answer] = {}
    calls: list[str] = []

    def require(task: dict[str, Any], read: Callable[[str], Any]) -> Answer:
        calls.append(task["pr_url"])
        key = name(task["pr_url"], len(calls))
        if key not in kept:
            with patch("scripts.swarm.store.shared_client", return_value=None):
                kept[key] = JUDGED(task, read)
        return kept[key]

    return require


@pytest.mark.feature("landed-change-read-once")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("landed-change-read-once")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param(lambda url, call: call, id="nothing is kept"),
        pytest.param(lambda url, call: url, id="a failed read is kept"),
        pytest.param(lambda url, call: min(call, 2), id="one answer serves every landing"),
    ],
)
def test_the_check_fails_on_a_judge_that_keeps_the_wrong_answers(name: Callable[[str, int], object]) -> None:
    with patch.object(tests_only_proof, "require", _planted(name)):
        assert fresh_proof.CHECKS[NAME]() is False
