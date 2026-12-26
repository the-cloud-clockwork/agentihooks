"""The fresh session check that a session gets a standing brain text once."""

from typing import Any

import pytest

from hooks.context import broadcast
from scripts.swarm import fresh_proof

CHECK = "standing-broadcast-sent-once"


def _never(*_: Any) -> str:
    return ""


def _always(*_: Any) -> str:
    return "held"


def _nothing(session_id: str) -> None:
    return None


@pytest.mark.feature("standing-broadcast-sent-once")
def test_the_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.parametrize(
    ("name", "fault"), [("_should_skip", _never), ("_should_skip", _always), ("forget_told", _nothing)]
)
@pytest.mark.feature("standing-broadcast-sent-once")
def test_the_check_fails_when_text_repeats_or_stays_away(
    monkeypatch: pytest.MonkeyPatch, name: str, fault: object
) -> None:
    monkeypatch.setattr(broadcast, name, fault)
    assert fresh_proof.CHECKS[CHECK]() is False
