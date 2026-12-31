from __future__ import annotations

import importlib
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import owned_clients
from hooks.lifecycle.liveness import Snapshot
from scripts import owned_launches

pytestmark = [
    pytest.mark.feature("owned-resource-provenance"),
    pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe evidence"),
]


@pytest.mark.parametrize("close_input,close_output", [(False, False), (True, False), (False, True), (True, True)])
@pytest.mark.parametrize("extra_socket", [False, True])
@pytest.mark.feature("owned-resource-provenance")
def test_claimed_stdio_requires_both_peers_gone_and_keeps_unknown_sockets(
    tmp_path: Path, close_input: bool, close_output: bool, extra_socket: bool
) -> None:
    api = importlib.import_module("scripts.owned_exec")
    owner = tmp_path / "project"
    owner.mkdir()
    home = tmp_path / "registry"
    code = "import time; print('ready', flush=True); time.sleep(30)"
    if extra_socket:
        code = "import socket; s=socket.socket(socket.AF_UNIX); " + code
    argv, env = api.command((sys.executable, "-c", code), kind="serena-server", owner_directory=owner, home=home)
    with subprocess.Popen(
        argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    ) as child:
        try:
            assert child.stdin is not None and child.stdout is not None
            assert child.stdout.readline() == "ready\n"
            record = owned_launches.read_records(home)[0]
            assert record["identity"] == owned_launches.identity(child.pid)
            assert record["client_mode"] == "stdio"
            assert record["stdio"] == {
                str(fd): (Path("/proc") / str(child.pid) / "fd" / str(fd)).readlink().as_posix() for fd in (0, 1)
            }
            if close_input:
                child.stdin.close()
            if close_output:
                child.stdout.close()
            snap = Snapshot(owned_launches.boot_id(), 100, time.time())
            observed = owned_clients.clients(record, snap, home, Path("/proc"))
            if not (close_input and close_output):
                assert observed is True
            elif extra_socket:
                assert observed is None
            else:
                assert observed is False
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.feature("owned-resource-provenance")
def test_stdio_evidence_change_is_unknown_and_does_not_read_protocol_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observe = getattr(owned_clients, "stdio_clients")
    record: dict[str, Any] = {
        "identity": owned_launches.identity(os.getpid()),
        "client_mode": "stdio",
        "stdio": {"0": "pipe:[1]", "1": "pipe:[2]"},
    }
    monkeypatch.setattr(owned_clients.os, "read", lambda *args: pytest.fail("must not consume protocol input"))
    assert observe(record, Path("/proc")) is None


@pytest.mark.feature("owned-resource-provenance")
def test_stdio_pipe_inspection_failure_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    observe = getattr(owned_clients, "stdio_clients")
    record: dict[str, Any] = {
        "identity": owned_launches.identity(os.getpid()),
        "client_mode": "stdio",
        "stdio": {str(fd): (Path("/proc/self/fd") / str(fd)).readlink().as_posix() for fd in (0, 1)},
    }

    def denied(*args: Any, **kwargs: Any) -> int:
        raise PermissionError("unreadable pipe")

    monkeypatch.setattr(owned_clients.os, "open", denied)
    assert observe(record, Path("/proc")) is None
