from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import owned
from hooks.lifecycle.owned_records import record_path
from scripts import owned_exec, owned_launches
from tests.lifecycle.test_owned import process, snapshot

DAY = 86400


@pytest.fixture
def machine(tmp_path: Path) -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-one")
    process(proc, 101, 1001)
    return proc, tmp_path / "state"


def write(home: Path, **changes: Any) -> dict[str, Any]:
    record = {
        "id": "a" * 32,
        "kind": "hook-helper",
        "identity": None,
        "owner": None,
        "created_at": 1000,
        "scope": "",
        "protected": False,
        "phase": "pending",
        **changes,
    }
    owned_launches.atomic(record_path(home, record["id"]), record)
    return record


def swept(home: Path, proc: Path, now: float, monkeypatch: pytest.MonkeyPatch) -> tuple[str, bool]:
    sent = Mock()
    monkeypatch.setattr(owned, "send_signal", sent)
    [row] = owned.sweep_owned(snapshot(proc, now), home, act=True, proc=proc)["records"]
    sent.assert_not_called()
    assert row["action"] == "keep"
    logged = json.loads((home / "gc-owned.jsonl").read_text().splitlines()[-1])
    assert logged["records"][0]["reason"] == row["reason"]
    return row["reason"], owned.read_records(home) == []


EARLIER = {"identity": {"boot_id": "boot-zero", "pid": 101, "start_time": 1001}, "phase": "running"}


@pytest.mark.feature("owned-record-retirement")
@pytest.mark.parametrize(
    ("changes", "age", "why", "gone"),
    [
        pytest.param({}, DAY + 1, "launch never claimed", True, id="never claimed for a day"),
        pytest.param({}, DAY - 1, "unproven launch identity", False, id="claim may still come"),
        pytest.param({"phase": "running"}, DAY + 1, "unproven launch identity", False, id="claimed without identity"),
        pytest.param({"created_at": "soon"}, DAY + 1, "unproven launch identity", False, id="odd time"),
        pytest.param({"created_at": None}, DAY + 1, "unproven launch identity", False, id="no time"),
        pytest.param({"created_at": True}, DAY + 1, "unproven launch identity", False, id="a flag as time"),
        pytest.param({"created_at": float("nan")}, DAY + 1, "unproven launch identity", False, id="not a number"),
        pytest.param(EARLIER, DAY + 1, "started before this boot", True, id="earlier boot"),
        pytest.param(EARLIER, DAY - 1, "boot identity uncertain or changed", False, id="earlier boot today"),
        pytest.param(
            {**EARLIER, "created_at": "soon"}, DAY + 1, "boot identity uncertain or changed", False, id="boot, odd time"
        ),
    ],
)
def test_a_record_without_a_process_on_this_boot_is_retired_after_a_day_and_nothing_is_signalled(
    machine: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
    age: float,
    why: str,
    gone: bool,
) -> None:
    proc, home = machine
    write(home, **changes)
    assert swept(home, proc, 1000 + age, monkeypatch) == (why, gone)


@pytest.mark.feature("owned-record-retirement")
def test_an_unreadable_boot_retires_no_record(machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    proc, home = machine
    write(home, **EARLIER)
    (proc / "sys/kernel/random/boot_id").unlink()
    assert swept(home, proc, 1000 + 2 * DAY, monkeypatch) == ("boot identity uncertain or changed", False)


@pytest.mark.feature("owned-record-retirement")
def test_a_record_its_caller_removed_during_the_read_is_no_unreadable_record(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, home = machine
    write(home)
    original = Path.read_text

    def removed(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name == f"{'a' * 32}.json":
            path.unlink()
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", removed)
    assert owned.read_records(home) == []


def body(folder: Path, name: str) -> Path:
    script = folder / "probe.py"
    seen = folder / "seen.json"
    registry = folder / "registry"
    wait = "import time; time.sleep(60)" if name == "timeout" else ""
    script.write_text(
        "import json, pathlib, sys\n"
        "sys.stdin.read()\n"
        f"rows = [json.loads(p.read_text()) for p in pathlib.Path({str(registry)!r}).glob('owned-launches/*.json')]\n"
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps(rows))\n"
        f"{wait}\n"
        "print('[]')\n"
    )
    return script


@pytest.mark.feature("owned-record-retirement")
@pytest.mark.parametrize("name", ["condition", "finder", "timeout"])
def test_a_waited_child_is_recorded_while_it_runs_and_leaves_no_record_behind(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config
    from hooks.context import conditions
    from hooks.filters.finders import scripts

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(config, "CONDITIONS_TIMEOUT_SEC", 30)
    script = body(tmp_path, name)
    if name == "finder":
        assert scripts._execute(script, "text", "path", "Read") == []
    else:
        entry = {"file": "probe.py", "path": str(script), "ext": ".py", "source": "proof"}
        result = conditions.execute(entry, "pre", {"cwd": str(tmp_path)}, 5 if name == "timeout" else 30)
        assert ("error" in result) is (name == "timeout")
    [record] = json.loads((tmp_path / "seen.json").read_text())
    assert (record["kind"], record["phase"], record["owner"]["pid"]) == ("bounded-child", "running", os.getpid())
    assert owned_launches.read_records(registry) == []


@pytest.mark.feature("owned-record-retirement")
@pytest.mark.parametrize("name", ["refresh", "dependency"])
def test_a_reaped_kick_leaves_no_record_behind(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.lifecycle.test_owned_waiting_helpers import invoke

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setattr(os, "killpg", Mock())
    during: list[dict[str, Any]] = []

    def spawn(*_: Any, **__: Any) -> Mock:
        during.extend(owned_launches.read_records(registry))
        return Mock(pid=99999999, returncode=0)

    monkeypatch.setattr(subprocess, "Popen", spawn)
    assert invoke(name, tmp_path, monkeypatch) is True
    assert [row["kind"] for row in during] == ["bounded-child"]
    assert owned_launches.read_records(registry) == []


@pytest.mark.feature("owned-record-retirement")
def test_a_child_nobody_reaped_keeps_its_record() -> None:
    process_, ticket = owned_exec.start_piped(
        [sys.executable, "-c", "input()"], kind="bounded-child", env=dict(os.environ)
    )
    home = owned_launches.state_home()
    try:
        ticket.finish(process_)
        assert [row["id"] for row in owned.read_records(home)] == [ticket.record_id]
    finally:
        process_.communicate("end\n", timeout=30)
    ticket.finish(process_)
    assert owned.read_records(home) == []
    ticket.finish(process_)


class Started:
    """A stand in for a process constructor that notes the records at the moment of the start."""

    def __init__(self, process_: Any) -> None:
        self.process, self.records = process_, list[dict[str, Any]]()

    def __call__(self, *_: Any, **__: Any) -> Any:
        self.records += owned.read_records(owned_launches.state_home())
        return self.process


def store() -> Any:
    from scripts.events.redis_state import RedisStateStore
    from tests.store_double import StoreDouble

    return RedisStateStore(StoreDouble(), "scheduler")


def timer_sweep(folder: Path, monkeypatch: pytest.MonkeyPatch, started: Started) -> None:
    from hooks.lifecycle import timer

    monkeypatch.setattr(timer.subprocess, "Popen", started)
    payload = {"python": sys.executable, "root": str(folder), "home": str(folder)}
    timer.sweep({"payload": json.dumps(payload)}, "delivery-1", store())


def install_sweep(folder: Path, monkeypatch: pytest.MonkeyPatch, started: Started) -> None:
    from hooks.lifecycle import reinstall

    monkeypatch.setattr(reinstall.subprocess, "Popen", started)
    payload = {"python": sys.executable, "root": str(folder), "home": str(folder), "notify": ""}
    reinstall.sweep({"payload": json.dumps(payload)}, "delivery-1", store())


def agent_helper(folder: Path, monkeypatch: pytest.MonkeyPatch, started: Started) -> None:
    from hooks.context import broadcast
    from hooks.observability import agent_count, presence

    monkeypatch.setattr(broadcast, "running_agents", lambda: {"s1": {}})
    monkeypatch.setattr(presence, "hive_id", lambda environ: "rig-1")
    monkeypatch.setattr(agent_count, "lock_path", lambda: folder / agent_count.LOCK)
    monkeypatch.setenv("AGENTIHOOKS_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setattr(agent_count.subprocess, "Popen", started)
    agent_count.ensure()


def playback(folder: Path, monkeypatch: pytest.MonkeyPatch, started: Started) -> None:
    from hooks.context import voice_output

    def fetch(text: str, url: str, key: str, path: str) -> str:
        Path(path).write_bytes(b"0" * 200)
        return "200"

    monkeypatch.setattr(voice_output, "_fetch_audio", fetch)
    monkeypatch.setattr(voice_output, "_kill_existing_playback", lambda: None)
    monkeypatch.setattr(voice_output, "_find_player", lambda: ["ffplay"])
    monkeypatch.setattr(voice_output, "_is_macos", lambda: False)
    monkeypatch.setattr(voice_output, "_audio_path_for_player", lambda path: path)
    monkeypatch.setattr(voice_output.subprocess, "Popen", started)
    assert voice_output._speak_and_play("Hola", "http://voice")


@pytest.mark.feature("owned-detached-starts")
@pytest.mark.parametrize(
    ("start", "seconds"),
    [
        pytest.param(timer_sweep, 3600, id="sweep"),
        pytest.param(install_sweep, 7200, id="install"),
        pytest.param(playback, 600, id="voice"),
        pytest.param(agent_helper, None, id="agent count"),
    ],
)
def test_a_detached_start_is_recorded_with_its_owner_before_it_runs(
    start: Any, seconds: int | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = Started(Mock(pid=os.getpid()))
    start(tmp_path, monkeypatch, started)
    [before] = started.records
    assert (before["kind"], before["phase"], before["identity"]) == ("hook-helper", "pending", None)
    if seconds is None:
        assert before["owner"] == owned_launches.directory_identity(tmp_path, Path("/proc"))
    else:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        assert before["owner"]["kind"] == "execution"
        assert seconds - 60 < before["owner"]["deadline"] - uptime <= seconds
    [after] = owned.read_records(owned_launches.state_home())
    assert (after["phase"], after["identity"]) == ("running", owned_launches.identity(os.getpid(), Path("/proc")))


@pytest.mark.feature("owned-detached-starts")
@pytest.mark.parametrize("failed", [False, True])
def test_the_log_reader_is_recorded_while_it_reads_and_not_after(
    failed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.observability import container_logs

    reader = Mock(pid=os.getpid(), stdout=iter(["one\n"]), returncode=int(failed))
    reader.wait.return_value = int(failed)
    started = Started(reader)
    monkeypatch.setattr(container_logs.subprocess, "Popen", started)
    tailer = container_logs.ContainerLogTailer("docker", "test")
    if failed:
        with pytest.raises(subprocess.CalledProcessError):
            tailer._stream_output(["docker", "logs", "test"], None)
    else:
        assert tailer._stream_output(["docker", "logs", "test"], None) == ["one"]
    [before] = started.records
    assert (before["kind"], before["phase"]) == ("bounded-child", "pending")
    assert before["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert owned.read_records(owned_launches.state_home()) == []


@pytest.mark.feature("owned-detached-starts")
def test_a_scheduler_runner_is_owned_by_its_supervisor_and_leaves_no_record_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from threading import Event

    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_: tmp_path)
    monkeypatch.setattr(service, "build", lambda _: "one")
    stop = Event()
    runner = Mock(pid=os.getpid(), returncode=1)

    def ended() -> int:
        stop.set()
        return 1

    runner.poll.side_effect = ended
    started = Started(runner)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=started))
    assert service.supervise(stop) == 0
    [before] = started.records
    assert (before["kind"], before["phase"]) == ("scheduler-supervisor", "pending")
    assert before["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert owned.read_records(owned_launches.state_home()) == []


@pytest.mark.feature("owned-detached-starts")
@pytest.mark.parametrize(("owner_pid", "seconds"), [(None, None), (1, 5)])
def test_a_start_needs_exactly_one_owner_and_still_starts(
    owner_pid: int | None, seconds: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    child = Mock(pid=os.getpid())
    assert owned_launches.recorded("hook-helper", lambda: child, owner_pid=owner_pid, seconds=seconds) is child
    assert owned.read_records(owned_launches.state_home()) == []
    assert "started without an ownership record" in capsys.readouterr().err
