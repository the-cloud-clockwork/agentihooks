from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import pytest

from hooks.lifecycle import owned_unix
from hooks.lifecycle.liveness import take_snapshot
from hooks.lifecycle.owned_clients import clients
from hooks.proc import find
from scripts import mcp_client, owned_launches
from scripts.profiles import certify

pytestmark = pytest.mark.xdist_group(name="mcp-sdk")


@contextmanager
def serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stateless: bool = True, unknown_unix: bool = False
) -> Generator[tuple[dict[str, Any], int, subprocess.Popen[bytes], Path]]:
    registry = tmp_path / "registry"
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    env = {
        **os.environ,
        "AGENTIHOOKS_HOME": str(state),
        "MCP_CATEGORIES": "doctrine",
        "MCP_STATELESS_HTTP": "true" if stateless else "false",
    }
    original = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def spawn(command: Sequence[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        kwargs["stdin"] = subprocess.DEVNULL
        if unknown_unix:
            script = (
                "import runpy, socket\n"
                "unreported = socket.socket(socket.AF_UNIX)\n"
                f"unreported.bind({str(tmp_path / 'unknown.sock')!r})\n"
                "unreported.listen(1)\n"
                "runpy.run_module('hooks.mcp', run_name='__main__')\n"
            )
            command = (sys.executable, "-c", script)
        child = cast("subprocess.Popen[bytes]", original(command, **kwargs))
        children.append(child)
        return child

    monkeypatch.setattr(certify.subprocess, "Popen", spawn)
    with certify.serving(env, tmp_path / "server.log") as (port, pid):
        [record] = owned_launches.read_records(registry)
        assert record["identity"] == owned_launches.identity(pid, Path("/proc"))
        assert record["client_mode"] == ("stateless-http" if stateless else "sessionful-http")
        yield record, port, children[0], registry


def seen(record: dict[str, Any], registry: Path) -> bool | None:
    """What the server's own processes and those of this test say of its clients. A CI lab worker runs several test
    runs at once under one user, and their hidden processes would answer for this server too."""
    snap = take_snapshot()
    own = {os.getpid()}
    while found := {pid for pid, process in snap.table.items() if process.ppid in own} - own:
        own |= found
    with TemporaryDirectory() as folder:
        (Path(folder) / "sys").symlink_to("/proc/sys")
        for pid in own:
            (Path(folder) / str(pid)).symlink_to(Path("/proc") / str(pid))
        table = {pid: process for pid, process in snap.table.items() if pid in own}
        return clients(record, replace(snap, table=table), registry, Path(folder))


def observe(record: dict[str, Any], registry: Path, expected: bool | None) -> bool | None:
    deadline = time.monotonic() + 15
    while True:
        result = seen(record, registry)
        if result is expected or time.monotonic() >= deadline:
            return result
        time.sleep(0.05)


def refused_process(process: Path) -> str:
    try:
        lines = (process / "status").read_text(errors="replace").splitlines()
    except OSError:
        return "gone"
    fields = {name: value.split() for name, _, value in (line.partition(":") for line in lines)}
    user = "same user" if str(os.getuid()) in fields["Uid"] else "another user"
    return f"{fields['Name'][0]} {fields['State'][0]} {user}"


def descriptor_evidence(pid: int) -> dict[str, Any]:
    root = Path("/proc") / str(pid)
    descriptors = {}
    inodes = set()
    for descriptor in (root / "fd").iterdir():
        target = descriptor.readlink().as_posix()
        descriptors[descriptor.name] = target if target.startswith(("socket:[", "pipe:[")) else "file"
        if target.startswith("socket:["):
            inodes.add(target[8:-1])
    unix = []
    for line in (root / "net" / "unix").read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 7 and fields[6] in inodes:
            unix.append({"inode": fields[6], "type": fields[4], "state": fields[5], "named": len(fields) > 7})
    peers = owned_unix.peer_inodes()
    unreadable: dict[str, int] = {}
    external = 0
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal() or process.name == str(pid):
            continue
        try:
            with os.scandir(process / "fd") as holders:
                for descriptor in holders:
                    if Path(descriptor.path).readlink().as_posix() in {f"socket:[{inode}]" for inode in inodes}:
                        external += 1
        except OSError as exc:
            name = f"{type(exc).__name__} {refused_process(process)}"
            unreadable[name] = unreadable.get(name, 0) + 1
    return {
        "fds": descriptors,
        "unix": unix,
        "peers": None if peers is None else {inode: peers.get(int(inode)) for inode in inodes},
        "unreadable_holders": unreadable,
        "external_holders": external,
    }


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("stateless", [True, False])
def test_real_idle_http_server_is_told_idle_with_and_without_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stateless: bool
) -> None:
    with serving(tmp_path, monkeypatch, stateless=stateless) as (record, port, server, registry):
        assert observe(record, registry, False) is False, descriptor_evidence(server.pid)
        assert port > 0 and server.poll() is None


@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.feature("owned-server-without-report-ended")
def test_a_session_holds_its_server_between_two_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp.client.transports import StreamableHttpTransport

    with serving(tmp_path, monkeypatch, stateless=False) as (record, port, server, registry):

        async def session() -> list[bool | None]:
            async with mcp_client.connect(StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp")) as client:
                await client.list_tools()
                looks = [await asyncio.to_thread(seen, record, registry)]
                await asyncio.sleep(7)
                return [*looks, await asyncio.to_thread(seen, record, registry)]

        assert asyncio.run(session()) == [True, True], descriptor_evidence(server.pid)
        assert observe(record, registry, False) is False, descriptor_evidence(server.pid)


@pytest.mark.feature("owned-resource-provenance")
def test_real_idle_http_server_is_told_idle_beside_an_ended_process_nobody_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving(tmp_path, monkeypatch) as (record, _, server, registry):
        ended = os.posix_spawn(sys.executable, [sys.executable, "-c", ""], os.environ)
        try:
            os.waitid(os.P_PID, ended, os.WEXITED | os.WNOWAIT)
            assert refused_process(Path("/proc") / str(ended)).endswith("Z same user")
            assert observe(record, registry, False) is False, descriptor_evidence(server.pid)
        finally:
            os.waitpid(ended, 0)


HIDDEN = (
    "import ctypes, time\n"
    "assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0\n"
    "print('hidden', flush=True)\n"
    "time.sleep(120)\n"
)
LEAVE = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=subprocess.PIPE)\n"
    "assert child.stdout.readline() == b'hidden\\n'\n"
    "print(child.pid, flush=True)\n"
)


@contextmanager
def hidden_neighbour() -> Generator[None]:
    """A hidden process of this user that no process of this test is a parent of, as another test run leaves one."""
    started = subprocess.run([sys.executable, "-c", LEAVE, HIDDEN], stdout=subprocess.PIPE, check=True, timeout=30)
    neighbour = int(started.stdout)
    try:
        assert refused_process(Path("/proc") / str(neighbour)).endswith("same user")
        yield
        assert find(neighbour) is not None
    finally:
        os.kill(neighbour, signal.SIGKILL)


@contextmanager
def hidden_process() -> Generator[None]:
    with subprocess.Popen([sys.executable, "-c", HIDDEN], stdout=subprocess.PIPE) as child:
        try:
            assert child.stdout is not None
            assert child.stdout.readline() == b"hidden\n"
            process = Path("/proc") / str(child.pid)
            with pytest.raises(PermissionError):
                os.listdir(process / "fd")
            assert refused_process(process).endswith("same user")
            yield
            assert child.poll() is None
        finally:
            child.kill()


@pytest.mark.feature("owned-resource-provenance")
def test_real_idle_http_server_is_kept_by_a_younger_hidden_process_of_its_user_and_not_by_an_older_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with hidden_process(), serving(tmp_path, monkeypatch) as (record, _, server, registry):
        assert observe(record, registry, False) is False, descriptor_evidence(server.pid)
        with hidden_process():
            assert seen(record, registry) is None
        assert observe(record, registry, False) is False, descriptor_evidence(server.pid)


@pytest.mark.feature("owned-resource-provenance")
def test_real_idle_http_server_is_told_idle_beside_a_younger_hidden_process_of_another_test_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving(tmp_path, monkeypatch) as (record, _, server, registry), hidden_neighbour():
        assert observe(record, registry, False) is False, descriptor_evidence(server.pid)


@pytest.mark.feature("owned-resource-provenance")
def test_real_http_connection_remains_protected_with_internal_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving(tmp_path, monkeypatch) as (record, port, server, registry):
        with socket.create_connection(("127.0.0.1", port), timeout=15) as connection:
            connection.sendall(b"GET /mcp HTTP/1.1\r\nHost: localhost\r\n")
            assert observe(record, registry, True) is True, descriptor_evidence(server.pid)
        assert server.poll() is None


@pytest.mark.feature("owned-resource-provenance")
def test_real_http_with_an_unreported_unix_listener_keeps_unknown_client_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving(tmp_path, monkeypatch, unknown_unix=True) as (record, port, server, registry):
        assert observe(record, registry, None) is None, descriptor_evidence(server.pid)
        assert port > 0 and server.poll() is None
