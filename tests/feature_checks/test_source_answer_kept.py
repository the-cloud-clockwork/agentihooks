from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import ci_only_sources, fresh_proof
from scripts.swarm.store import SwarmError

pytestmark = pytest.mark.unit

NAME = "source-answer-kept"
JUDGED = ci_only_sources.place
Answer = ci_only_sources.Placed | ci_only_sources.Held


def _planted(name: Callable[[str, int], object]) -> Callable[..., Answer]:
    """A judge that keeps every answer, failed reads too, under the name it is given for a commit and a call."""
    kept: dict[object, Answer] = {}
    calls: list[str] = []

    def place(repo: str, sha: str, scripts: set[str], read: Callable[[str], Any]) -> Answer:
        calls.append(sha)
        key = name(sha, len(calls))
        if key not in kept:
            with patch("scripts.swarm.store.shared_client", return_value=None):
                try:
                    kept[key] = JUDGED(repo, sha, scripts, read)
                except SwarmError:
                    kept[key] = ci_only_sources.Held(min(scripts), "the read failed")
        return kept[key]

    return place


@pytest.mark.feature("landed-fix-sources-read-once")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("landed-fix-sources-read-once")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param(lambda sha, call: call, id="nothing is kept"),
        pytest.param(lambda sha, call: sha, id="a failed read is kept"),
        pytest.param(lambda sha, call: min(call, 2), id="one answer serves every commit"),
    ],
)
def test_the_check_fails_on_a_judge_that_keeps_the_wrong_answers(name: Callable[[str, int], object]) -> None:
    with patch.object(ci_only_sources, "place", _planted(name)):
        assert fresh_proof.CHECKS[NAME]() is False
