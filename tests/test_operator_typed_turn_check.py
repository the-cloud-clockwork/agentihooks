"""The fresh session check that his turn in a master pane opens on his prompt and ends with the turn."""

from collections.abc import Callable
from typing import Any

import pytest

from hooks.context import operator_mode
from scripts.feature_checks import operator_typed_turn
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "operator-typed-turn"


def _nothing(*_: object, **__: object) -> None:
    return None


def _shut(*_: object, **__: object) -> bool:
    return False


def _off_wins(prompt: str | None) -> str:
    return "off" if "operator off" in str(prompt) else ""


def _everyone(*_: object) -> bool:
    return True


@pytest.mark.feature("operator-presence-typed-turn")
def test_the_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is operator_typed_turn.holds
    assert operator_typed_turn.holds() is True


@pytest.mark.parametrize(
    ("name", "fault"), [("end_turn", _nothing), ("_heard", _shut), ("switch", _off_wins), ("_master", _everyone)]
)
@pytest.mark.feature("operator-presence-typed-turn")
def test_the_check_fails_when_his_turn_does_not_open_or_end_as_ordered(
    monkeypatch: pytest.MonkeyPatch, name: str, fault: Callable[..., Any]
) -> None:
    monkeypatch.setattr(operator_mode, name, fault)
    assert operator_typed_turn.holds() is False


@pytest.mark.feature("operator-presence-typed-turn")
def test_the_check_fails_when_an_automated_prompt_erases_his_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    observe = operator_mode.observe

    def erases(session_id: str | None, prompt: str | None, typed: bool, now: float | None = None) -> str:
        word = observe(session_id, prompt, typed, now)
        if not typed:
            operator_mode.end_turn({"session_id": session_id})
        return word

    monkeypatch.setattr(operator_mode, "observe", erases)
    assert operator_typed_turn.holds() is False
