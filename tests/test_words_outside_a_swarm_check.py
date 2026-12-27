"""The fresh session check that his words outside a swarm reach the shared store."""

import pytest

from hooks.context import operator_words
from scripts.events import memory
from scripts.feature_checks import words_outside_a_swarm
from scripts.swarm import fresh_proof


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_check_passes_on_the_code_a_session_runs() -> None:
    assert fresh_proof.CHECKS["words-outside-a-swarm-shared"]() is True


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_check_fails_when_nothing_is_published(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_words, "_publish_pending", lambda connection: None)
    assert words_outside_a_swarm.shared() is False


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_check_fails_when_words_with_no_bus_count_as_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    lost = memory.open_bus(memory.BusConfig()).state(operator_words.BUCKET)
    known = operator_words._shared
    monkeypatch.setattr(operator_words, "_shared", lambda: known() if operator_words._SHARED else lost)
    assert words_outside_a_swarm.shared() is False


@pytest.mark.feature("words-outside-a-swarm-shared")
def test_the_check_fails_when_the_launch_prompt_is_shared_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.account_sessions._cmdline", lambda pid, proc: ["claude"])
    assert words_outside_a_swarm.shared() is False
