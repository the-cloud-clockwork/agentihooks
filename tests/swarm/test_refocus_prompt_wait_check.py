from typing import Any

import pytest

from hooks.context import swarm_refocus
from scripts.feature_checks import refocus_prompt_wait
from scripts.swarm import fresh_proof

NAME = "refocus-never-holds-prompt"


@pytest.mark.wall_clock
@pytest.mark.feature("refocus-never-holds-prompt")
def test_the_fresh_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS[NAME] is refocus_prompt_wait.holds
    assert refocus_prompt_wait.holds()


@pytest.mark.wall_clock
@pytest.mark.feature("refocus-never-holds-prompt")
def test_the_fresh_session_check_fails_on_a_prompt_that_waits_for_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refocus_prompt_wait, "HELD_S", 1.5)
    monkeypatch.setattr(swarm_refocus, "PROMPT_WAIT_S", 10)
    assert not refocus_prompt_wait.holds()


@pytest.mark.feature("refocus-never-holds-prompt")
def test_the_fresh_session_check_fails_when_the_block_never_comes(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(ledger: dict[str, Any], task_id: str, cap: int) -> str:
        return ""

    monkeypatch.setattr(refocus_prompt_wait, "HELD_S", 0)
    monkeypatch.setattr(swarm_refocus, "build_block", nothing)
    assert not refocus_prompt_wait.holds()
