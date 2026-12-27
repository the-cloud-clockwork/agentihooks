"""The fresh session check that a text an agent types into a pane is not filed as the operator's words."""

from typing import Any

import pytest

from hooks.context import pane_texts
from scripts.feature_checks import pane_text_left_out
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("pane-text-of-agents-not-his")
def test_the_registered_check_holds_on_the_hooks_as_they_are() -> None:
    assert fresh_proof.CHECKS["pane-text-of-agents-not-his"] is pane_text_left_out.left_out
    assert pane_text_left_out.left_out() is True


@pytest.mark.feature("pane-text-of-agents-not-his")
def test_the_check_fails_once_the_sending_hook_keeps_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(_: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(pane_texts, "remember", nothing)
    assert pane_text_left_out.left_out() is False


@pytest.mark.feature("pane-text-of-agents-not-his")
def test_the_check_fails_once_his_repeat_of_a_sent_text_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pane_texts, "spend", pane_texts.typed)
    assert pane_text_left_out.left_out() is False
