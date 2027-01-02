"""The fresh session check that a close which traces a script through many others reads each fact once."""

import functools
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import script_close_reads_once
from scripts.swarm import ci_only_sources, fresh_proof

pytestmark = pytest.mark.unit

NAME = "script-close-reads-once"


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_registered_check_passes_and_asks_neither_github_nor_a_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.connect", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize("fact", script_close_reads_once.FACTS)
def test_the_check_fails_when_one_fact_is_read_again_for_each_script(
    monkeypatch: pytest.MonkeyPatch, fact: str
) -> None:
    def forgets(function: Callable[[str], Any]) -> Callable[[str], Any]:
        return function if function.__name__ == fact else functools.cache(function)

    monkeypatch.setattr(ci_only_sources, "cache", forgets)
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_check_fails_when_the_close_is_refused() -> None:
    held = ci_only_sources.Held(script_close_reads_once.CHAIN[0], "always")
    with patch.object(ci_only_sources.Tree, "place", return_value=held):
        assert fresh_proof.CHECKS[NAME]() is False
