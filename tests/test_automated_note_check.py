"""The fresh session check that a session gets the whole note on automated prompts once."""

from collections.abc import Callable

import pytest

from hooks.context import operator_mode
from hooks.targets import emitter
from scripts.feature_checks import automated_note
from scripts.swarm import fresh_proof

CHECK = "automated-note-sent-once"


def _nothing(*_: object) -> None:
    return None


def _always(session_id: str) -> str:
    return operator_mode.AUTOMATED


def _never(session_id: str) -> str:
    return operator_mode.AUTOMATED_AGAIN


@pytest.mark.feature("operator-presence-automated-prompts")
def test_the_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is automated_note.sent_once
    assert automated_note.sent_once() is True


@pytest.mark.parametrize(
    ("name", "fault"), [("automated_told", _nothing), ("_automated", _always), ("_automated", _never)]
)
@pytest.mark.feature("operator-presence-automated-prompts")
def test_the_check_fails_when_the_whole_note_repeats_or_stays_away(
    monkeypatch: pytest.MonkeyPatch, name: str, fault: Callable[..., object]
) -> None:
    monkeypatch.setattr(operator_mode, name, fault)
    assert automated_note.sent_once() is False


@pytest.mark.feature("operator-presence-automated-prompts")
def test_the_check_fails_when_a_note_that_never_left_the_hook_counts_as_told(monkeypatch: pytest.MonkeyPatch) -> None:
    def at_once(told: Callable[[], None]) -> None:
        told()

    monkeypatch.setattr(emitter, "when_last_sent", at_once)
    assert automated_note.sent_once() is False
