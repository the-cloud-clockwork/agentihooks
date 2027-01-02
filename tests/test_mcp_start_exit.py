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


@pytest.mark.feature("mcp-ended-server-exit")
@pytest.mark.parametrize("scenario", ["old_output", "multiline", "malformed"])
def test_start_output_belongs_to_this_server_and_does_not_expose_environment_fragments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    root = tmp_path / "checkout"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "__init__.py").touch()
    source = "raise SystemExit(29)\n"
    if scenario == "multiline":
        monkeypatch.setenv("MULTILINE_OUTPUT", "x" * 70000 + "\nprivate final line")
        source = "import os\nprint(os.environ['MULTILINE_OUTPUT'], flush=True)\n" + source
    (root / "hooks" / "mcp.py").write_text(source)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", "8642")
    monkeypatch.setattr(mcp_daemon, "healthy", lambda *args: False)
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: False)
    mcp_daemon.logfile().parent.mkdir(parents=True)
    mcp_daemon.logfile().write_text("stale output from another server\n")
    if scenario == "malformed":
        from scripts import local_secret

        monkeypatch.setattr(local_secret, "refusal", lambda *args: None)
        (tmp_path / "state" / ".env").write_bytes(b"\xff")
        (tmp_path / "state" / "companion.env").write_text("PLANTED_VALUE=private configured value\n")
    assert mcp_daemon.main("start", sys.executable, str(root)) == 1
    told = capsys.readouterr().err
    assert "exit code 29" in told
    assert "private final line" not in told
    assert "stale output from another server" not in told
    assert len(told) < 5000


@pytest.mark.feature("mcp-ended-server-exit")
@pytest.mark.parametrize(("code", "status", "cause"), [("1", "23", "exit code 23"), ("2", "15", "signal SIGTERM (15)")])
def test_start_names_the_ended_systemd_servers_cause_and_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: str, status: str, cause: str
) -> None:
    from types import SimpleNamespace
    from typing import BinaryIO, cast

    properties = {"ExecMainCode": code, "ExecMainStatus": status, "InvocationID": "a" * 32}
    calls: list[list[str]] = []

    def journal(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        cast(BinaryIO, kwargs["stdout"]).write(b"journal final marker\nunpatterned-private-sentinel\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setenv("PLANTED_DIAGNOSTIC_VALUE", "unpatterned-private-sentinel")
    monkeypatch.setattr(
        mcp_daemon,
        "ensure_running",
        lambda *args, **kwargs: mcp_daemon.DaemonState(running=False, backend="systemd", starting=True),
    )
    monkeypatch.setattr(mcp_daemon, "served_pid", lambda: None)
    monkeypatch.setattr(mcp_daemon, "_unit_property", lambda name: properties.get(name, ""))
    monkeypatch.setattr(mcp_daemon.subprocess, "run", journal)
    assert mcp_daemon.main("start", sys.executable, "/unused") == 1
    told = capsys.readouterr().err
    assert cause in told
    assert "journal final marker" in told
    assert "unpatterned-private-sentinel" not in told
    assert len(calls) == 1
    assert "_SYSTEMD_INVOCATION_ID=" + "a" * 32 in calls[0]


@pytest.mark.feature("mcp-ended-server-exit")
@pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(), reason="requires process command line liveness")
def test_start_collects_the_exit_status_when_liveness_disappears_before_poll_observes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from subprocess import Popen
    from typing import cast

    root = tmp_path / "checkout"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "__init__.py").touch()
    (root / "hooks" / "mcp.py").write_text("raise SystemExit(31)\n")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setattr(mcp_daemon, "healthy", lambda *args: False)
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: False)
    launch = getattr(mcp_daemon, "_spawn_detached")
    budgets: list[float] = []

    def delayed_poll(python: str, transport: str, cwd: str) -> Popen[bytes]:
        child = cast(Popen[bytes], launch(python, transport, cwd))
        collect = child.wait

        def wait(timeout: float | None = None) -> int:
            assert timeout is not None
            budgets.append(timeout)
            return collect(timeout=timeout)

        monkeypatch.setattr(child, "poll", lambda: None)
        monkeypatch.setattr(child, "wait", wait)
        return child

    monkeypatch.setattr(mcp_daemon, "_spawn_detached", delayed_poll)
    assert mcp_daemon.main("start", sys.executable, str(root)) == 1
    assert "exit code 31" in capsys.readouterr().err
    assert len(budgets) == 1
    assert 0 <= budgets[0] <= mcp_daemon.PORT_WAIT_SECONDS
