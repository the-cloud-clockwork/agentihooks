"""The fresh session check that the broadcast record forgets an ended session and keeps a resumed one."""

from typing import Any

import pytest

from hooks.context import broadcast
from scripts.swarm import fresh_proof

CHECK = "broadcast-record-forgets-ended-session"
SUB_AGENT_CHECK = "broadcast-record-forgets-ended-sub-agent"


def _nothing(*_: Any) -> None:
    return None


@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_the_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.parametrize("name", ["_set_ended_aside", "_bring_back", "mark_session_closed"])
@pytest.mark.feature("broadcast-record-forgets-ended-session")
def test_the_check_fails_when_a_step_is_missing(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(broadcast, name, _nothing)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_the_sub_agent_check_passes_on_the_installed_code() -> None:
    assert fresh_proof.CHECKS[SUB_AGENT_CHECK]() is True


@pytest.mark.parametrize("name", ["end_sub_agent", "_bring_back", "_reopen_sub_agent"])
@pytest.mark.feature("broadcast-record-forgets-ended-sub-agent")
def test_the_sub_agent_check_fails_when_a_step_is_missing(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(broadcast, name, _nothing)
    assert fresh_proof.CHECKS[SUB_AGENT_CHECK]() is False
