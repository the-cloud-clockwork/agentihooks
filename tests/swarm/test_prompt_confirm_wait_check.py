import pytest

from hooks import hook_manager
from scripts.feature_checks import prompt_confirm_wait
from scripts.swarm import fresh_proof

NAME = "confirm-never-holds-prompt"


@pytest.mark.wall_clock
@pytest.mark.feature("confirm-never-holds-prompt")
def test_the_fresh_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS[NAME] is prompt_confirm_wait.holds
    assert prompt_confirm_wait.holds()


@pytest.mark.wall_clock
@pytest.mark.feature("confirm-never-holds-prompt")
def test_the_fresh_session_check_fails_on_a_prompt_that_waits_for_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt_confirm_wait, "HELD_S", 1.5)
    monkeypatch.setattr(hook_manager, "_CONFIRM_WAIT_S", 10)
    assert not prompt_confirm_wait.holds()


@pytest.mark.feature("confirm-never-holds-prompt")
def test_the_fresh_session_check_fails_when_no_later_event_confirms(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(session_id: str) -> None:
        return None

    monkeypatch.setattr(prompt_confirm_wait, "HELD_S", 0)
    monkeypatch.setattr(hook_manager, "_confirm_inbox", nothing)
    assert not prompt_confirm_wait.holds()
