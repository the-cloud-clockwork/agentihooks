import contextlib
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call

import pytest

from hooks.lifecycle import codex_refresh_kick as kick
from scripts.owned_exec import target_environment

FLAG = {"AGENTIHOOKS_AICODE_TOKEN_REFRESH": "true"}


@pytest.fixture(autouse=True)
def _installed_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.codex_authority.configured", lambda: "hive-gq8n")
    monkeypatch.setattr("scripts.hive.registry.seeded_id", lambda: "hive-gq8n")


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(kick.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(kick.subprocess, "Popen", lambda argv, **kwargs: calls.append((argv, kwargs)) or Mock(pid=4242))
    monkeypatch.setattr(kick.os, "killpg", lambda pid, sig: None)
    return calls


def _stamp(home, hours_old):
    stamp = home / "codex-refresh.stamp"
    stamp.touch()
    at = time.time() - hours_old * 3600
    os.utime(stamp, (at, at))
    return stamp


def test_a_machine_that_is_not_the_refresh_authority_pays_nothing(tmp_path, spawned):
    assert kick.kick(tmp_path, {}) is False
    assert kick.kick(tmp_path, {"AGENTIHOOKS_AICODE_TOKEN_REFRESH": "false"}) is False
    assert not spawned and not (tmp_path / "codex-refresh.stamp").exists()


def test_a_fresh_stamp_starts_nothing(tmp_path, spawned):
    _stamp(tmp_path, 5)
    assert kick.kick(tmp_path, FLAG) is False
    assert not spawned


def test_a_stale_or_missing_stamp_touches_it_and_starts_one_detached_refresh(
    tmp_path: Path, spawned: list[tuple[Sequence[str], dict[str, Any]]]
) -> None:
    stamp = _stamp(tmp_path, 7)
    assert kick.kick(tmp_path, FLAG) is True
    assert time.time() - stamp.stat().st_mtime < 60
    stamp.unlink()
    assert kick.kick(tmp_path, FLAG) is True
    assert stamp.exists()
    expected = (
        sys.executable,
        "-m",
        "scripts.owned_exec",
        "--no-stdio",
        "--",
        "/usr/bin/agentihooks",
        "codex",
        "refresh",
    )
    assert [tuple(argv) for argv, _ in spawned] == [expected] * 2
    assert all(kwargs["start_new_session"] for _, kwargs in spawned)


def test_the_interval_comes_from_the_environment(tmp_path, spawned):
    _stamp(tmp_path, 2)
    assert kick.kick(tmp_path, {**FLAG, "AGENTIHOOKS_AICODE_TOKEN_REFRESH_INTERVAL_H": "1"}) is True
    assert len(spawned) == 1


def test_a_failure_to_start_is_swallowed_and_leaves_no_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(kick.shutil, "which", lambda name: "/usr/bin/agentihooks")

    def boom(argv, **kwargs):
        raise OSError("no fork")

    monkeypatch.setattr(kick.subprocess, "Popen", boom)
    assert kick.kick(tmp_path, FLAG) is False
    assert not (tmp_path / "codex-refresh.stamp").exists()


def test_a_missing_agentihooks_binary_is_logged_and_leaves_no_stamp(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(kick.shutil, "which", lambda name: None)
    monkeypatch.setattr(kick, "log", lambda message, data: logged.append((message, data)))
    assert kick.kick(tmp_path, FLAG) is False
    assert logged == [("codex refresh kick skipped: agentihooks is not on PATH", {})]
    assert not (tmp_path / "codex-refresh.stamp").exists()


NOW = 1_800_000_000.0


def _aged(home, seconds, monkeypatch):
    monkeypatch.setattr(kick.time, "time", lambda: NOW)
    stamp = home / "codex-refresh.stamp"
    stamp.touch()
    os.utime(stamp, (NOW - seconds, NOW - seconds))


def test_the_child_is_detached_from_every_stream(
    tmp_path: Path, spawned: list[tuple[Sequence[str], dict[str, Any]]]
) -> None:
    assert kick.kick(tmp_path, FLAG) is True
    [(argv, settings)] = spawned
    assert tuple(argv) == (
        sys.executable,
        "-m",
        "scripts.owned_exec",
        "--no-stdio",
        "--",
        "/usr/bin/agentihooks",
        "codex",
        "refresh",
    )
    assert {key: value for key, value in settings.items() if key != "env"} == {
        "stdin": kick.subprocess.DEVNULL,
        "stdout": kick.subprocess.DEVNULL,
        "stderr": kick.subprocess.DEVNULL,
        "start_new_session": True,
    }
    environment = target_environment(settings["env"])
    assert set(environment) == set(os.environ)
    assert all(value == os.environ[name] for name, value in environment.items())


def test_a_missing_home_folder_is_created(tmp_path, spawned):
    home = tmp_path / "a" / "b"
    assert kick.kick(home, FLAG) is True
    assert (home / "codex-refresh.stamp").exists()


@pytest.mark.parametrize(
    "interval, age, due",
    [("1", 3600, True), ("1", 3599.5, False), ("1", 3600.5, True), ("", 6 * 3600, True), ("soon", 5 * 3600, False)]
    + [("soon", 6 * 3600, True)],
)
def test_the_stamp_is_due_at_exactly_the_interval(interval, age, due, tmp_path, spawned, monkeypatch):
    _aged(tmp_path, age, monkeypatch)
    environ = {**FLAG, "AGENTIHOOKS_AICODE_TOKEN_REFRESH_INTERVAL_H": interval}
    assert kick.kick(tmp_path, environ) is due


def test_a_failure_is_logged_with_its_error_and_a_quiet_node_logs_nothing(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(kick, "log", lambda message, data: logged.append((message, data)))
    monkeypatch.setattr(kick.shutil, "which", lambda name: "/usr/bin/agentihooks")

    def boom(argv, **kwargs):
        raise OSError("no fork")

    monkeypatch.setattr(kick.subprocess, "Popen", boom)
    assert kick.kick(tmp_path, {}) is False
    assert logged == []
    assert kick.kick(tmp_path, FLAG) is False
    assert logged == [("codex refresh kick failed", {"error": "no fork"})]


@pytest.mark.feature("codex-renewal-never-cut")
@pytest.mark.parametrize("outlives", [False, True], ids=["completed", "timeout"])
@pytest.mark.parametrize("group_gone", [False, True], ids=["live-group", "exited-group"])
def test_an_ended_refresh_has_its_group_killed_and_a_running_one_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outlives: bool, group_gone: bool
) -> None:
    process = Mock(pid=4242)
    process.wait.side_effect = [subprocess.TimeoutExpired("agentihooks", 1.0) if outlives else 0]
    killpg = Mock(side_effect=ProcessLookupError if group_gone else None)
    monkeypatch.setattr(kick.shutil, "which", lambda name: "/usr/bin/agentihooks")
    monkeypatch.setattr(kick.subprocess, "Popen", lambda argv, **kwargs: process)
    monkeypatch.setattr(kick.os, "killpg", killpg)
    assert kick.kick(tmp_path, FLAG) is True
    assert process.wait.call_args_list == [call(timeout=1.0)]
    assert killpg.call_args_list == ([] if outlives else [call(4242, signal.SIGKILL)])


@pytest.mark.wall_clock
@pytest.mark.feature("codex-renewal-never-cut")
@pytest.mark.parametrize(
    "script, expected, survives",
    [("sleep 0.1\nexit 3\n", 3, False), ("sleep 30 &\nwait\n", None, True), ("sleep 30 &\nexit 0\n", 0, False)],
    ids=["fast", "slow", "leaves-a-child"],
)
def test_the_kick_returns_in_time_and_only_a_running_refresh_outlives_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, expected: int | None, survives: bool
) -> None:
    exe = tmp_path / "agentihooks"
    exe.write_text(f"#!/bin/sh\n{script}")
    exe.chmod(0o755)
    started: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def spawn(*args: Any, **settings: Any) -> subprocess.Popen[bytes]:
        started.append(popen(*args, **settings))
        return started[-1]

    monkeypatch.setattr(kick.shutil, "which", lambda name: str(exe))
    monkeypatch.setattr(kick.subprocess, "Popen", spawn)
    began = time.monotonic()
    try:
        assert kick.kick(tmp_path, FLAG) is True
        elapsed = time.monotonic() - began
        returncode = started[0].poll()
        deadline = time.monotonic() + 2
        while True:
            rows = subprocess.check_output(["ps", "-eo", "pid=,pgid=,stat="], text=True).splitlines()
            survivors = [
                row for row in rows if int(row.split()[1]) == started[0].pid and not row.split()[2].startswith("Z")
            ]
            if survives or not survivors or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    finally:
        if started:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(started[0].pid, signal.SIGKILL)
            started[0].wait()
    assert elapsed < 5
    assert returncode == expected
    assert bool(survivors) is survives
