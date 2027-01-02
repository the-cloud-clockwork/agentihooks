from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts import mcp_daemon


@pytest.mark.feature("mcp-ended-server-exit")
@pytest.mark.parametrize("ending", ["code", "signal"])
@pytest.mark.parametrize("late", [False, True])
def test_start_names_the_ended_servers_cause_and_last_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ending: str, late: bool
) -> None:
    root = tmp_path / "checkout"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "__init__.py").touch()
    launches = root / "launches"
    (root / "hooks" / "mcp.py").write_text(
        "import os, signal, sys, time\n"
        "from pathlib import Path\n"
        f"with Path({str(launches)!r}).open('a') as out: out.write('launch\\n')\n"
        f"time.sleep({0.15 if late else 0.02})\n"
        "print('old first line', flush=True)\n"
        "for n in range(30): print('padding line', flush=True)\n"
        "print('final stdout marker', flush=True)\n"
        "print(os.environ['PLANTED_DIAGNOSTIC_VALUE'], file=sys.stderr, flush=True)\n"
        "print('final stderr marker', file=sys.stderr, flush=True)\n"
        + ("sys.exit(23)\n" if ending == "code" else "os.kill(os.getpid(), signal.SIGTERM)\n")
    )
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setenv("PLANTED_DIAGNOSTIC_VALUE", "unpatterned-private-sentinel")
    monkeypatch.setattr(mcp_daemon, "healthy", lambda *args: False)
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: False)
    if late:
        monkeypatch.setattr(mcp_daemon, "PORT_WAIT_SECONDS", 0.05)
    try:
        assert mcp_daemon.main("start", sys.executable, str(root)) == 1
        told = capsys.readouterr()
        assert ("exit code 23" if ending == "code" else "signal SIGTERM (15)") in told.err
        assert "final stdout marker" in told.err
        assert "final stderr marker" in told.err
        assert "old first line" not in told.err
        assert "unpatterned-private-sentinel" not in told.err
        assert launches.read_text().splitlines() == ["launch"]
        assert not mcp_daemon.pidfile().exists()
        assert ("still starting" in told.out) is late
    finally:
        mcp_daemon.stop()


@pytest.mark.feature("mcp-ended-server-exit")
def test_start_names_a_silent_servers_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "checkout"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "__init__.py").touch()
    (root / "hooks" / "mcp.py").write_text("raise SystemExit(7)\n")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setattr(mcp_daemon, "healthy", lambda *args: False)
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: False)
    assert mcp_daemon.main("start", sys.executable, str(root)) == 1
    assert "exit code 7" in capsys.readouterr().err
