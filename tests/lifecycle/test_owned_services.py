from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import owned
from scripts import owned_launches, serena_router_daemon
from scripts.owned_launches import directory_identity, identity, read_records, state_home
from scripts.scheduler import service
from scripts.swarm import fresh_proof
from tests.lifecycle.test_owned import process, snapshot

PROC = Path("/proc")
STORE = {"REDIS_URL": "redis://proof.invalid/0", "AGENTIHOOKS_SWARM_STORE": "records"}


def supervisor(monkeypatch: pytest.MonkeyPatch, folder: Path, popen: Mock) -> bool:
    monkeypatch.setattr(service, "runtime_dir", lambda *_: folder)
    monkeypatch.setattr(service, "installed", lambda: True)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL))
    return service.ensure_running(STORE)


def router(monkeypatch: pytest.MonkeyPatch, folder: Path, popen: Mock) -> bool:
    monkeypatch.setattr(serena_router_daemon.mcp_daemon, "state_dir", lambda: folder)
    monkeypatch.setattr(serena_router_daemon.subprocess, "Popen", popen)
    return serena_router_daemon._start_pidfile("python") is popen.return_value


SERVICES = [
    pytest.param(supervisor, "scheduler-supervisor", id="scheduler"),
    pytest.param(router, "serena-server", id="serena"),
]


@pytest.mark.feature("owned-machine-services")
@pytest.mark.parametrize(("start", "kind"), SERVICES)
def test_a_machine_service_is_recorded_before_it_starts_with_its_state_folder_as_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, start: Any, kind: str
) -> None:
    before: list[dict[str, Any]] = []

    def spawn(*_: Any, **__: Any) -> Mock:
        before.extend(read_records(state_home()))
        return popen.return_value

    popen = Mock(side_effect=spawn, return_value=Mock(pid=os.getpid()))
    assert start(monkeypatch, tmp_path, popen)
    owner = directory_identity(tmp_path, PROC)
    assert [(row["kind"], row["phase"], row["owner"]) for row in before] == [(kind, "pending", owner)]
    (record,) = read_records(state_home())
    assert (record["phase"], record["identity"]) == ("running", identity(os.getpid(), PROC))


@pytest.mark.feature("owned-machine-services")
@pytest.mark.parametrize("step", ["prepare_process", "claim_process"])
@pytest.mark.parametrize(("start", "kind"), SERVICES)
def test_a_machine_service_starts_though_its_record_cannot_be_written(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    start: Any,
    kind: str,
    step: str,
) -> None:
    monkeypatch.setattr(owned_launches, step, Mock(side_effect=OSError("read only")))
    popen = Mock(return_value=Mock(pid=os.getpid()))
    assert start(monkeypatch, tmp_path, popen)
    popen.assert_called_once()
    assert capsys.readouterr().err == f"{kind} started without an ownership record: read only\n"


@pytest.mark.feature("owned-machine-services")
@pytest.mark.parametrize("check", ["scheduler-one-per-store", "scheduler-carries-no-agent"])
def test_a_check_that_starts_a_stand_in_scheduler_leaves_no_record_on_the_machine(check: str) -> None:
    assert fresh_proof.CHECKS[check]()
    assert read_records(state_home()) == []


def row(port: int, state: str, inode: int) -> str:
    return f" 0: 0100007F:{port:04X} 0200007F:01BB {state} 00000000:00000000 00:00000000 00000000 1000 0 {inode} 1"


OUT, LISTENS, OTHERS = row(50000, "01", 77), row(50000, "0A", 77), row(50000, "0A", 99)


@pytest.mark.feature("owned-outgoing-connection")
@pytest.mark.parametrize(
    ("kind", "rows", "connected"),
    [
        pytest.param("hook-helper", [OUT], False, id="a helper on its own call"),
        pytest.param("scheduler-supervisor", [OUT], False, id="a supervisor on its store"),
        pytest.param("hook-helper", [OUT, OTHERS], True, id="a port somebody listens on"),
        pytest.param("hook-helper", [OTHERS, OUT], True, id="the listener named first"),
        pytest.param("hook-helper", [LISTENS], None, id="a helper that listens"),
        pytest.param("tool-server", [OUT], True, id="a server"),
    ],
)
def test_only_a_connection_on_a_listened_port_is_a_client_of_a_kind_that_serves_nobody(
    tmp_path: Path, kind: str, rows: list[str], connected: bool | None
) -> None:
    proc = tmp_path / "proc"
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-one")
    process(proc, 101, 1001)
    (proc / "101/fd/3").symlink_to("socket:[77]")
    (proc / "101/net").mkdir()
    (proc / "101/net/tcp").write_text("\n".join(["header", *rows]) + "\n")
    (proc / "101/net/tcp6").write_text("header\n")
    home = tmp_path / "state"
    owned.record_process(kind, 101, home=home, proc=proc)
    (record,) = read_records(home)
    assert owned.clients(record, snapshot(proc), home, proc) is connected
