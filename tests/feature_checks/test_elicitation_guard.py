"""The fresh session check of the question before all enforcements are cleared and of the declined question."""

from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import operator_mode
from hooks.mcp import enforcement
from scripts.feature_checks import elicitation_guard
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("elicitation-declined-operator-away")
def test_the_registered_check_holds_on_the_code_as_it_is(tmp_path: Path) -> None:
    assert fresh_proof.CHECKS["elicitation-guard"] is elicitation_guard.read
    assert elicitation_guard.read() is True
    assert elicitation_guard.probe(tmp_path) is True


def _never_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_mode, "takes_questions", lambda _session: True)


def _always_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_mode, "takes_questions", lambda _session: False)


def _never_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enforcement, "_clearing_all", lambda **_arguments: "")


@pytest.mark.feature("elicitation-declined-operator-away")
@pytest.mark.parametrize("broken", [_never_declined, _always_declined, _never_asked])
def test_the_check_fails_once_a_pane_is_answered_wrong_or_a_clear_asks_nothing(
    broken: Callable[[pytest.MonkeyPatch], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken(monkeypatch)
    assert elicitation_guard.probe(tmp_path) is False
