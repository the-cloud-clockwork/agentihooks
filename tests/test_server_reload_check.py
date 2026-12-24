"""The fresh session check that the shared MCP server of the installed build starts and answers a reload."""

from pathlib import Path

import pytest

from scripts import mcp_daemon, tool_deps
from scripts.feature_checks import server_reload
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("profile-reload-notice")
def test_the_registered_check_passes_once_the_server_answers_a_reload() -> None:
    assert fresh_proof.CHECKS["mcp-server-reload"] is server_reload.answered
    assert server_reload.answered() is True


@pytest.mark.feature("profile-reload-notice")
def test_the_registered_check_fails_once_the_server_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_deps, "command_python", lambda: Path("/bin/false"))
    assert server_reload.answered() is False


@pytest.mark.feature("profile-reload-notice")
def test_the_registered_check_fails_once_the_server_does_not_know_the_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_daemon, "RELOAD_PATH", "/agentihooks/absent")
    assert server_reload.answered() is False
