"""The fresh session check of a stack's own database says no once the session's one wins again."""

import pytest

from scripts.feature_checks import stack_own_database
from scripts.swarm import fresh_proof, stack_env, stack_init

pytestmark = pytest.mark.unit


@pytest.mark.feature("stack-own-database-wins")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["stack-own-database"] is stack_own_database.kept
    assert stack_own_database.kept() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("stack-own-database-wins")
@pytest.mark.parametrize("chooser", [stack_env, stack_init])
def test_the_check_fails_once_the_settings_or_the_command_take_the_session_one(
    monkeypatch: pytest.MonkeyPatch, chooser: object
) -> None:
    monkeypatch.setattr(chooser, "own_database", lambda values: "")
    assert stack_own_database.kept() is False


@pytest.mark.feature("stack-own-database-wins")
def test_the_check_fails_once_a_stack_with_none_loses_the_session_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack_init, "own_database", lambda values: "any")
    assert stack_own_database.kept() is False
