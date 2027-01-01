"""A server whose process lives and that has not answered yet is still starting: init waits for it, no start stops it."""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import install, mcp_daemon

SERVER = """
import http.server, os, sys, time

start, first_look, dies = (float(os.environ[name]) for name in ("SLOW_START", "SLOW_LOOK", "SLOW_DIES"))
if dies:
    time.sleep(dies)
    sys.exit(3)
time.sleep(start)


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(first_look)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["MCP_PORT"])), Health).serve_forever()
"""

Slow = Callable[..., Path]


@pytest.fixture
def slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Slow]:
    """A checkout whose server takes the given seconds to listen, to answer a look, or to end."""
    root = tmp_path / "checkout"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "__init__.py").touch()
    (root / "hooks" / "mcp.py").write_text(SERVER)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        monkeypatch.setenv("MCP_PORT", str(free.getsockname()[1]))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("AGENTIHOOKS_MCP_TRANSPORT", "http")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setattr(os, "devnull", str(root / "hooks" / "__init__.py"))
    monkeypatch.setattr(install, "AGENTIHOOKS_ROOT", root)
    monkeypatch.setattr(install, "_resolve_server_python", lambda: Path(sys.executable))

    def make(*, start: float = 0, look: float = 0, dies: float = 0) -> Path:
        for name, seconds in (("SLOW_START", start), ("SLOW_LOOK", look), ("SLOW_DIES", dies)):
            monkeypatch.setenv(name, str(seconds))
        return root

    yield make
    mcp_daemon.stop()


def _init() -> None:
    install._ensure_mcp_daemon("http")  # pyright: ignore[reportPrivateUsage]


def _session_start(root: Path) -> mcp_daemon.DaemonState:
    return mcp_daemon.ensure_running("http", sys.executable, str(root), restart=False)


def _pid() -> int:
    return int(mcp_daemon.read_pidfile()["pid"])


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_init_ends_well_when_its_living_server_answers_after_four_seconds(slow: Slow) -> None:
    slow(start=5)
    _init()
    assert mcp_daemon.healthy()


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.parametrize("action", ["start", "restart"])
def test_the_command_ends_well_when_its_living_server_answers_after_four_seconds(slow: Slow, action: str) -> None:
    root = slow(start=6)
    assert mcp_daemon.main(action, sys.executable, str(root)) == 0
    assert mcp_daemon.healthy()


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.parametrize("action", ["start", "restart"])
def test_the_command_tells_a_server_that_dies_at_start_without_the_long_wait(
    slow: Slow, capsys: pytest.CaptureFixture[str], action: str
) -> None:
    root = slow(dies=0.1)
    assert mcp_daemon.main(action, sys.executable, str(root)) == 1
    told = capsys.readouterr()
    assert "exited immediately" in told.err
    assert "still starting" not in told.out


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_a_second_start_keeps_the_server_that_is_still_starting(slow: Slow) -> None:
    root = slow(start=6)
    assert not _session_start(root).running
    first = _pid()
    assert _session_start(root).running
    assert _pid() == first


@pytest.mark.wall_clock
@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_a_session_start_during_the_wait_of_init_neither_waits_longer_nor_stops_the_server(slow: Slow) -> None:
    root = slow(start=15)
    with ThreadPoolExecutor(1) as pool:
        init = pool.submit(_init)
        time.sleep(5)
        first, begun = _pid(), time.monotonic()
        state = _session_start(root)
        waited = time.monotonic() - begun
        init.result()
    assert _pid() == first
    assert not state.running
    assert waited < mcp_daemon.PORT_WAIT_SECONDS + 1
    assert mcp_daemon.healthy()


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_a_living_server_that_answers_one_look_late_keeps_its_process(slow: Slow) -> None:
    root = slow(look=1)
    assert not mcp_daemon.healthy()
    mcp_daemon.ensure_running("http", sys.executable, str(root))
    record = mcp_daemon.read_pidfile() | {"started_at": "2026-01-01T00:00:00+0000"}
    mcp_daemon.pidfile().write_text(json.dumps(record))
    assert _session_start(root).running
    assert _pid() == record["pid"]


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_init_fails_loudly_when_its_server_ends_during_the_wait(slow: Slow, capsys: pytest.CaptureFixture[str]) -> None:
    slow(dies=5)
    with pytest.raises(SystemExit) as failure:
        _init()
    assert failure.value.code == 1
    assert "exited" in capsys.readouterr().out


@pytest.mark.feature("mcp-http-daemon-lifecycle")
def test_init_fails_loudly_when_the_start_limit_passes(
    slow: Slow, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(mcp_daemon, "START_LIMIT_SECONDS", 5)
    slow(start=60)
    with pytest.raises(SystemExit) as failure:
        _init()
    assert failure.value.code == 1
    assert "did not answer" in capsys.readouterr().out


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.parametrize(("age", "stops"), [(3.0, 0), (10_000.0, 1)], ids=["still starting", "long up and silent"])
def test_a_unit_is_stopped_only_when_it_is_silent_past_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: float, stops: int
) -> None:
    commands: list[str] = []

    def systemctl(command: list[str], **_: object) -> SimpleNamespace:
        commands.append(command[2])
        entered = str(int((time.monotonic() - age) * 1_000_000))
        shown = {"is-active": "active", "show": entered if "ActiveEnterTimestampMonotonic" in command else "0"}
        return SimpleNamespace(returncode=0, stdout=shown.get(command[2], ""), stderr="")

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "systemd")
    monkeypatch.setattr(mcp_daemon, "_systemctl_usable", lambda: True)
    monkeypatch.setattr(mcp_daemon, "unit_installed", lambda: True)
    monkeypatch.setattr(mcp_daemon, "PORT_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(mcp_daemon, "_answer", lambda *_a, **_k: None)
    monkeypatch.setattr(subprocess, "run", systemctl)
    assert not _session_start(tmp_path).running
    assert commands.count("stop") == stops


@pytest.fixture
def clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time the daemon code reads, and a home of its own whose server is this process."""
    now = [datetime(2026, 12, 29, 10, tzinfo=UTC).timestamp()]
    told = SimpleNamespace(
        strftime=lambda form: time.strftime(form, time.localtime(now[0])), monotonic=time.monotonic, sleep=time.sleep
    )
    dated = SimpleNamespace(now=lambda zone: datetime.fromtimestamp(now[0], zone), strptime=datetime.strptime)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setattr(mcp_daemon, "time", told)
    monkeypatch.setattr(mcp_daemon, "datetime", dated)
    return now


def _restart_itself(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What the self restart ran, with the process left as it is."""
    from scripts.mcp_serving import restart

    ran: list[object] = []
    monkeypatch.setattr(os, "execve", lambda *call: ran.append(call))
    restart.replace_process()
    return ran


def _old_record(pid: int) -> dict[str, object]:
    record: dict[str, object] = {
        "pid": pid,
        "transport": "http",
        "host": "127.0.0.1",
        "port": 8642,
        "started_at": "2026-01-01T00:00:00+0000",
        "argv": [sys.executable, "-m", "hooks.mcp"],
    }
    mcp_daemon.pidfile().write_text(json.dumps(record))
    return record


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.parametrize(("later", "kept"), [(3, True), (10_000, False)], ids=["still starting", "long up and silent"])
def test_a_server_that_restarted_itself_counts_from_that_restart(
    clock: list[float], monkeypatch: pytest.MonkeyPatch, later: int, kept: bool
) -> None:
    record = _old_record(os.getpid())
    assert _restart_itself(monkeypatch)
    renewed = mcp_daemon.read_pidfile()
    assert datetime.strptime(renewed.pop("started_at"), "%Y-%m-%dT%H:%M:%S%z").timestamp() == clock[0]
    assert renewed == {name: value for name, value in record.items() if name != "started_at"}

    stopped: list[bool] = []
    monkeypatch.setattr(mcp_daemon, "PORT_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(mcp_daemon, "LATE_ANSWER_SECONDS", 0.1)
    monkeypatch.setattr(mcp_daemon, "pid_alive", lambda pid: True)
    monkeypatch.setattr(mcp_daemon, "_answer", lambda *_a, **_k: None)
    monkeypatch.setattr(mcp_daemon, "_stop_unlocked", lambda: stopped.append(True))
    monkeypatch.setattr(mcp_daemon, "_start_pidfile", lambda *_: mcp_daemon.DaemonState(False, "pidfile"))
    clock[0] += later
    assert _session_start(mcp_daemon.state_dir()).starting is kept
    assert stopped == ([] if kept else [True])


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.xdist_group("mcp-sdk")
def test_a_self_restart_leaves_the_record_of_another_server_and_makes_none(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _restart_itself(monkeypatch)
    assert mcp_daemon.read_pidfile() == {}
    record = _old_record(os.getppid())
    assert _restart_itself(monkeypatch)
    assert mcp_daemon.read_pidfile() == record


@pytest.mark.feature("mcp-http-daemon-lifecycle")
@pytest.mark.xdist_group("mcp-sdk")
def test_a_record_that_cannot_be_written_does_not_hold_the_self_restart(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(record: dict[str, object]) -> None:
        raise OSError("no space left on device")

    _old_record(os.getpid())
    monkeypatch.setattr(mcp_daemon, "_write_pidfile", full)
    assert _restart_itself(monkeypatch)
