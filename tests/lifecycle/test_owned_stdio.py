from __future__ import annotations

import contextlib
import importlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import owned_clients
from hooks.lifecycle.liveness import Snapshot
from scripts import owned_exec, owned_launches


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
            assert record["identity"] == owned_launches.identity(child.pid, Path("/proc"))
            assert record["client_mode"] == "stdio"
            assert record["stdio"] == {
                str(fd): (Path("/proc") / str(child.pid) / "fd" / str(fd)).readlink().as_posix() for fd in (0, 1)
            }
            if close_input:
                child.stdin.close()
            if close_output:
                child.stdout.close()
            snap = Snapshot(owned_launches.boot_id(Path("/proc")), 100, time.time())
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
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


LANGUAGE_SERVER_BELOW = """
import socket, subprocess, threading, time
pair = socket.socketpair()
pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
below = []
threading.Thread(target=lambda: (below.append(subprocess.Popen(["cat"], **pipes)), time.sleep(30)), daemon=True).start()
while not below:
    time.sleep(0.01)
listener = socket.create_server(("127.0.0.1", 0))
print(listener.getsockname()[1], flush=True)
time.sleep(30)
"""


@pytest.mark.parametrize(
    ("beside", "answers"),
    [
        ("nothing", {False}),
        ("router still there", {True}),
        ("pipe held outside", {True, None}),
        ("caller on its port", {True}),
    ],
)
@pytest.mark.feature("hung-search-server-ended")
def test_a_server_whose_router_is_gone_is_free_unless_somebody_outside_still_reaches_it(
    tmp_path: Path, beside: str, answers: set[bool | None]
) -> None:
    argv, env = owned_exec.command((sys.executable, "-c", LANGUAGE_SERVER_BELOW), kind="serena-server", home=tmp_path)
    log, journal = socket.socketpair()
    reader, writer = os.pipe()
    held = (reader,) if beside == "pipe held outside" else ()
    with (
        log,
        journal,
        subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=journal.fileno(),
            text=True,
            pass_fds=held,
        ) as child,
        contextlib.ExitStack() as opened,
    ):
        opened.callback(child.kill)
        opened.callback(os.close, reader)
        opened.callback(os.close, writer)
        assert child.stdin is not None and child.stdout is not None
        port = int(child.stdout.readline())
        if beside == "caller on its port":
            opened.enter_context(socket.create_connection(("127.0.0.1", port), timeout=10))
        if beside != "router still there":
            child.stdin.close()
            child.stdout.close()
        (record,) = owned_launches.read_records(tmp_path)
        snap = Snapshot(owned_launches.boot_id(Path("/proc")), 100, time.time())
        assert owned_clients.clients(record, snap, tmp_path, Path("/proc")) in answers


@pytest.mark.feature("owned-resource-provenance")
def test_stdio_evidence_change_is_unknown_and_does_not_read_protocol_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observe = getattr(owned_clients, "stdio_clients")
    record: dict[str, Any] = {
        "identity": owned_launches.identity(os.getpid(), Path("/proc")),
        "client_mode": "stdio",
        "stdio": {"0": "pipe:[1]", "1": "pipe:[2]"},
    }
    monkeypatch.setattr(owned_clients.os, "read", lambda *args: pytest.fail("must not consume protocol input"))
    assert observe(record, Path("/proc")) is None


@pytest.mark.feature("owned-resource-provenance")
def test_stdio_pipe_inspection_failure_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    observe = getattr(owned_clients, "stdio_clients")
    record: dict[str, Any] = {
        "identity": owned_launches.identity(os.getpid(), Path("/proc")),
        "client_mode": "stdio",
        "stdio": {str(fd): (Path("/proc/self/fd") / str(fd)).readlink().as_posix() for fd in (0, 1)},
    }

    def denied(*args: Any, **kwargs: Any) -> int:
        raise PermissionError("unreadable pipe")

    monkeypatch.setattr(owned_clients.os, "open", denied)
    assert observe(record, Path("/proc")) is None
