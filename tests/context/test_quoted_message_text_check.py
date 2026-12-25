"""The fresh session check of quoted message text answers no once the guard refuses the message or passes a run."""

import pytest

from hooks.context import local_test_guard
from hooks.hook_manager import BlockAction
from scripts.feature_checks import quoted_message_text
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("local-test-guard-quoted-text")
def test_the_registered_check_passes_also_where_local_runs_are_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    assert fresh_proof.CHECKS["quoted-message-text"] is quoted_message_text.read_as_text
    assert quoted_message_text.read_as_text() is True


@pytest.mark.feature("local-test-guard-quoted-text")
def test_the_check_fails_once_every_command_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(payload: dict[str, object]) -> None:
        raise BlockAction("refused")

    monkeypatch.setattr(local_test_guard, "check_local_tests", refuse)
    assert quoted_message_text.read_as_text() is False


@pytest.mark.feature("local-test-guard-quoted-text")
def test_the_check_fails_once_a_real_run_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_test_guard, "check_local_tests", lambda payload: None)
    assert quoted_message_text.read_as_text() is False
