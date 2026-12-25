"""The fresh session check of hidden test runs answers no once the guard passes a run or refuses a look alike."""

import pytest

from hooks.context import local_test_guard
from hooks.hook_manager import BlockAction
from scripts.feature_checks import hidden_test_runs
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("local-test-guard-hidden-forms")
def test_the_registered_check_passes_also_where_local_runs_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    assert fresh_proof.CHECKS["hidden-test-runs"] is hidden_test_runs.refused
    assert hidden_test_runs.refused() is True


@pytest.mark.feature("local-test-guard-hidden-forms")
def test_the_check_fails_once_every_command_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(payload: dict[str, object]) -> None:
        raise BlockAction("refused")

    monkeypatch.setattr(local_test_guard, "check_local_tests", refuse)
    assert hidden_test_runs.refused() is False


@pytest.mark.feature("local-test-guard-hidden-forms")
def test_the_check_fails_once_a_hidden_run_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_test_guard, "check_local_tests", lambda payload: None)
    assert hidden_test_runs.refused() is False
