from __future__ import annotations

import json
import os
import pickle
import signal
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import _async
from hooks.lifecycle import owned
from scripts import owned_launches
from tests.lifecycle.test_owned import end_owner, process, snapshot


@pytest.fixture
def machine(tmp_path: Path) -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-one")
    (proc / "uptime").write_text("100.0 0.0")
    process(proc, 101, 1001)
    process(proc, 102, 1002, "launcher")
    return proc, tmp_path / "durable"


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("kind", ["hook-helper", "bounded-child"])
def test_detached_execution_keeps_its_bounded_owner_after_the_launcher_ends(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    record_id = owned_launches.prepare_job(kind, 60, home=home, proc=proc, parent_pid=102)
    owned_launches.claim_process(record_id, 101, home=home, proc=proc)
    record = owned.read_records(home)[0]
    assert record["owner"]["launcher"] == {"boot_id": "boot-one", "pid": 102, "start_time": 1002}
    end_owner(proc)
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    send = Mock()
    monkeypatch.setattr(owned, "send_signal", send)
    before_deadline = replace(snapshot(proc, 120), now=1e15)
    row = owned.sweep_owned(before_deadline, home, act=True, proc=proc)["records"][0]
    assert row["action"] == "keep" and row["reason"] == "owner alive"
    send.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_expired_execution_becomes_collectable_after_confirmation_grace(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = owned_launches.prepare_job("hook-helper", 60, home=home, proc=proc, parent_pid=102)
    owned_launches.claim_process(record_id, 101, home=home, proc=proc)
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    send = Mock()
    monkeypatch.setattr(owned, "send_signal", send)
    owned.sweep_owned(snapshot(proc, 161), home, act=True, proc=proc)
    send.assert_not_called()
    row = owned.sweep_owned(snapshot(proc, 201), home, act=True, proc=proc)["records"][0]
    assert row["action"] == "term"
    send.assert_called_once()
    assert row["reason"] == "owner gone and no client"


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("clock", ["unreadable", "nan 0", "inf 0"])
def test_unproven_execution_clock_never_becomes_a_dead_owner(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, clock: str
) -> None:
    proc, home = machine
    (proc / "uptime").write_text(clock)
    record_id = owned_launches.prepare_job("hook-helper", 60, home=home, proc=proc, parent_pid=102)
    owned_launches.claim_process(record_id, 101, home=home, proc=proc)
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    row = owned.sweep_owned(snapshot(proc, 1e6), home, act=True, proc=proc)["records"][0]
    assert row["action"] == "keep" and row["reason"] == "owner uncertain"


@pytest.mark.feature("owned-resource-provenance")
def test_reaped_intermediate_identity_and_reason_are_audited_before_record_retirement(
    machine: tuple[Path, Path],
) -> None:
    proc, home = machine
    record_id = owned_launches.prepare_job("bounded-child", 60, home=home, proc=proc, parent_pid=102)
    owned_launches.claim_process(record_id, 101, home=home, proc=proc)
    (proc / "101").rename(proc / "ended-child")
    owned_launches.record_reaped(record_id, 101, 0, home=home)
    report = owned.sweep_owned(snapshot(proc), home, proc=proc)
    row = report["records"][0]
    assert row["reason"] == "resource gone" and "reaped" in row["outcome"]
    assert owned.read_records(home) == []
    saved = [json.loads(line) for line in (home / "gc-owned.jsonl").read_text().splitlines()]
    assert any("reaped" in item["records"][0]["outcome"] for item in saved if "records" in item)


@pytest.mark.feature("owned-resource-provenance")
def test_async_launcher_reserves_worker_and_intermediate_before_the_first_fork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / ".agentihooks"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(_async, "_LOG_FILE", home / "logs/async-hooks.log")

    def fork() -> int:
        records = owned.read_records(home)
        assert sorted(row["kind"] for row in records) == ["bounded-child", "hook-helper"]
        assert all(row["identity"] is None and row["owner"] for row in records)
        return 99999999

    monkeypatch.setattr(os, "fork", fork)
    monkeypatch.setattr(os, "waitpid", lambda *_: (99999999, 0))
    _async.fork_and_call(print, "job", timeout_sec=60, task_name="recorded-helper")
    records = owned.read_records(home)
    assert len(records) == 2
    assert "reaped" in next(row for row in records if row["kind"] == "bounded-child")["outcome"]


@pytest.mark.feature("owned-resource-provenance")
def test_failed_job_ticket_prevents_fork_without_propagating_to_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_async, "_LOG_FILE", tmp_path / "logs/async-hooks.log")
    monkeypatch.setattr(owned_launches, "prepare_job", Mock(side_effect=OSError("registry unavailable")), raising=False)
    fork = Mock()
    monkeypatch.setattr(os, "fork", fork)
    _async.fork_and_call(print, "job", task_name="refused-launch")
    fork.assert_not_called()
    assert "registry unavailable" in _async._LOG_FILE.read_text()


@pytest.mark.feature("owned-resource-provenance")
def test_fresh_worker_claims_before_calling_the_job_and_records_its_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "durable"
    record_id = owned_launches.prepare_job("hook-helper", 30, home=home)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", record_id)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_HOME", str(home))
    job = tmp_path / "job"
    with job.open("wb") as handle:
        pickle.dump((str, ("completed",), {}), handle)
    loaded = pickle.load

    def read(handle: Any) -> Any:
        assert owned.read_records(home)[0]["identity"]["pid"] == os.getpid()
        return loaded(handle)

    def leave(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(pickle, "load", read)
    monkeypatch.setattr(_async, "leave", leave)
    try:
        with pytest.raises(SystemExit) as exited:
            _async.run_job(str(job), "30", "recorded-helper")
    finally:
        signal.alarm(0)
    assert exited.value.code == 0
    assert owned.read_records(home)[0]["outcome"] == "completed"


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("missing", ["fcntl", "O_DIRECTORY"])
def test_hook_ownership_import_survives_a_platform_without_fcntl(missing: str) -> None:
    code = f"""
import builtins
import os
import tempfile
from pathlib import Path
original = builtins.__import__
def without_fcntl(name, *args, **kwargs):
    if name == "fcntl":
        raise ModuleNotFoundError(name)
    return original(name, *args, **kwargs)
if {missing!r} == "fcntl":
    builtins.__import__ = without_fcntl
else:
    del os.O_DIRECTORY
import hooks._async
from scripts import owned_launches
with tempfile.TemporaryDirectory() as folder:
    owned_launches.prepare_job("hook-helper", 1, home=Path(folder))
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stderr
