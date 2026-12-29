from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_session_start_waits_for_the_daemon_kick() -> None:
    from hooks.lifecycle import codex_refresh_kick, login_warning_kick, start_kicks

    events = []
    with (
        patch("scripts.mcp_daemon.ensure", side_effect=lambda: events.append("daemon") or True),
        patch.object(codex_refresh_kick, "kick", side_effect=lambda: events.append("refresh")),
        patch.object(login_warning_kick, "kick"),
    ):
        start_kicks.kick()
        events.append("returned")
    assert events == ["daemon", "refresh", "returned"]


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.parametrize("startup", ["normal", "slow", "nothing", "dies"])
def test_the_session_kick_starts_a_stopped_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, startup: str
) -> None:
    import socket
    import sys
    import time

    from hooks.lifecycle import mcp_kick
    from scripts import mcp_daemon, tool_deps

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", str(port))
    monkeypatch.setenv("MCP_CATEGORIES", "channels")
    python = Path(sys.executable)
    if startup in {"slow", "dies"}:
        python = tmp_path / "delayed-python"
        python.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time\n"
            + ("sys.exit(0)\n" if startup == "dies" else "time.sleep(6)\n")
            + f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n"
        )
        python.chmod(0o755)
    monkeypatch.setattr(tool_deps, "command_python", lambda: python)
    if startup == "nothing":
        monkeypatch.setattr(mcp_kick, "kick", lambda: None)
    assert not mcp_daemon.healthy()
    try:
        mcp_kick.kick()
        deadline = time.monotonic() + 60
        while not mcp_daemon.healthy():
            assert mcp_daemon.pid_alive(mcp_daemon.read_pidfile().get("pid"))
            assert time.monotonic() < deadline
            time.sleep(0.05)
        first = mcp_daemon.read_pidfile()["pid"]
        mcp_kick.kick()
        assert mcp_daemon.read_pidfile()["pid"] == first
    finally:
        mcp_daemon.stop()


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_a_failed_session_kick_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    from hooks.lifecycle import mcp_kick

    with patch("scripts.mcp_daemon.ensure", return_value=False):
        mcp_kick.kick()
    assert "MCP" in capsys.readouterr().err
