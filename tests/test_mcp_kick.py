from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_session_start_waits_for_the_daemon_kick() -> None:
    from hooks.lifecycle import start_kicks

    events = []
    with (
        patch("scripts.mcp_daemon.ensure", side_effect=lambda: events.append("daemon") or True),
        patch.object(start_kicks.codex_refresh_kick, "kick", side_effect=lambda: events.append("refresh")),
        patch.object(start_kicks.login_warning_kick, "kick"),
    ):
        start_kicks.kick()
        events.append("returned")
    assert events == ["daemon", "refresh", "returned"]


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_the_session_kick_starts_a_stopped_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.lifecycle import mcp_kick
    from scripts import mcp_daemon

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_daemon, "_answer", lambda *a, **k: None)
    with patch.object(
        mcp_daemon, "ensure_running", return_value=mcp_daemon.DaemonState(running=True, backend="pidfile")
    ) as start:
        mcp_kick.kick()
    start.assert_called_once()


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_a_failed_session_kick_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    from hooks.lifecycle import mcp_kick

    with patch("scripts.mcp_daemon.ensure", return_value=False):
        mcp_kick.kick()
    assert "MCP" in capsys.readouterr().err
