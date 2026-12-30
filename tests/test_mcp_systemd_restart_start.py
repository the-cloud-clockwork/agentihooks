from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import local_secret, mcp_daemon


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [20_000.0]
    epoch = datetime(2026, 12, 29, 10, tzinfo=UTC)
    monkeypatch.setattr(
        mcp_daemon,
        "time",
        SimpleNamespace(
            monotonic=lambda: now[0],
            sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
            strftime=lambda form: (epoch + timedelta(seconds=now[0] - 20_000)).strftime(form),
        ),
    )
    monkeypatch.setattr(
        mcp_daemon,
        "datetime",
        SimpleNamespace(
            now=lambda zone: (epoch + timedelta(seconds=now[0] - 20_000)).astimezone(zone),
            strptime=datetime.strptime,
        ),
    )
    return now


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[float]) -> tuple[dict[str, str], list[str]]:
    properties = {"ActiveEnterTimestampMonotonic": "1000000000", "MainPID": str(os.getpid())}
    commands: list[str] = []
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "systemd")
    monkeypatch.setattr(mcp_daemon, "_systemctl_usable", lambda: True)
    monkeypatch.setattr(mcp_daemon, "_systemd_unit_active", lambda: True)
    monkeypatch.setattr(mcp_daemon, "_unit_property", properties.__getitem__)
    monkeypatch.setattr(mcp_daemon, "pid_alive", lambda pid: True)
    monkeypatch.setattr(mcp_daemon, "healthy", lambda *_: False)
    monkeypatch.setattr(local_secret, "refusal", lambda port: None)
    monkeypatch.setattr(mcp_daemon, "_stop_unlocked", lambda: commands.append("stop"))
    monkeypatch.setattr(
        mcp_daemon,
        "_start_systemd",
        lambda *_: commands.append("start") or mcp_daemon.DaemonState(False, "systemd"),
    )
    mcp_daemon._write_pidfile({"pid": os.getpid(), "started_at": "2026-01-01T00:00:00+0000"})
    return properties, commands


@pytest.mark.feature("mcp-systemd-self-restart-start-time")
@pytest.mark.parametrize("answers_after", [None, 3.0], ids=["silent", "answers-after-late-grace"])
def test_a_systemd_self_restart_gets_the_full_session_start_allowance(
    server: tuple[dict[str, str], list[str]],
    clock: list[float],
    monkeypatch: pytest.MonkeyPatch,
    answers_after: float | None,
) -> None:
    properties, commands = server
    unit_start = properties["ActiveEnterTimestampMonotonic"]
    mcp_daemon.renew_start()
    clock[0] += 3
    began = clock[0]
    if answers_after is not None:
        monkeypatch.setattr(mcp_daemon, "healthy", lambda *_: clock[0] - began >= answers_after)

    state = mcp_daemon.ensure_running("http", sys.executable, str(mcp_daemon.ROOT), restart=False)

    assert commands == []
    assert state.pid == os.getpid()
    assert state.running is (answers_after is not None)
    assert state.starting is (answers_after is None)
    assert clock[0] - began == pytest.approx(4.0 if answers_after is None else 3.0, abs=0.03)
    assert properties["ActiveEnterTimestampMonotonic"] == unit_start


@pytest.mark.feature("mcp-systemd-self-restart-start-time")
@pytest.mark.parametrize(
    ("entered", "record_start", "starting"),
    [
        ("19997000000", "2026-01-01T00:00:00+0000", True),
        ("19997000000", "2026-12-29T10:01:00+0000", True),
        ("20060000000", "2026-12-29T10:00:00+0000", True),
        ("0", "2026-12-29T10:00:00+0000", True),
        ("", "2026-12-29T10:00:00+0000", True),
        ("unavailable", "2026-12-29T10:00:00+0000", True),
        ("19997000000", None, True),
        ("19997000000", "invalid", True),
        ("1000000000", "2026-01-01T00:00:00+0000", False),
        ("1000000000", None, False),
        ("1000000000", "invalid", False),
    ],
)
def test_session_start_uses_the_newer_usable_systemd_or_record_start(
    server: tuple[dict[str, str], list[str]], clock: list[float], entered: str, record_start: str | None, starting: bool
) -> None:
    properties, commands = server
    properties["ActiveEnterTimestampMonotonic"] = entered
    record = {"pid": os.getpid()}
    mcp_daemon._write_pidfile(record if record_start is None else record | {"started_at": record_start})
    began = clock[0]

    state = mcp_daemon.ensure_running("http", sys.executable, str(mcp_daemon.ROOT), restart=False)

    assert state.starting is starting
    assert not state.running
    assert commands == ([] if starting else ["stop", "start"])
    assert clock[0] - began == pytest.approx(4.0 if starting else 2.0, abs=0.03)
