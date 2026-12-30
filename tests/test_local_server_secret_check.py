"""The fresh session check that a local server started with a secret refuses a caller without it."""

from pathlib import Path

import pytest

from scripts import local_secret, tool_deps
from scripts.feature_checks import local_server_secret
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_the_registered_check_passes_once_the_server_refuses_a_caller_without_the_secret() -> None:
    assert fresh_proof.CHECKS["local-server-asks-secret"] is local_server_secret.asked
    assert local_server_secret.asked() is True


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_the_registered_check_fails_on_a_server_that_asks_for_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_secret, "VARIABLE", "AGENTIHOOKS_NO_SERVER_READS_THIS")
    assert local_server_secret.asked() is False


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_the_registered_check_fails_once_the_server_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_deps, "command_python", lambda: Path("/bin/false"))
    assert local_server_secret.asked() is False
