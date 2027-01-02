from __future__ import annotations

import errno
import json
import os
import select
import stat
import time
from pathlib import Path
from typing import Any

from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.owned_records import POLICIES, atomic, identity, record_path, state_home, valid_identity
from hooks.lifecycle.owned_unix import descriptor_links, held_elsewhere, internal_sockets, unix_clients
from scripts.owned_launches import stdio_identity

CODE_MODE_HELPER = "codex-code-mode"


def publish_clients(
    record_id: str,
    pid: int,
    count: int,
    *,
    home: Path | None = None,
    proc: Path = Path("/proc"),
    now: float | None = None,
) -> None:
    home = state_home(home)
    record = json.loads(record_path(home, record_id).read_text())
    current = identity(pid, proc)
    if count < 0 or current is None or current != record.get("identity"):
        raise ValueError("client publisher does not own the recorded server")
    atomic(
        home / "owned-clients" / f"{record_id}.json",
        {
            "identity": current,
            "count": count,
            "observed_at": time.time() if now is None else now,
        },
    )


def pipe_clients(pipes: set[str], pid: int, snap: Snapshot, proc: Path) -> bool:
    for other in snap.table:
        if other == pid:
            continue
        for descriptor in (proc / str(other) / "fd").iterdir():
            if descriptor.readlink().as_posix() in pipes:
                return True
    return False


def tcp_clients(sockets: set[str], pid: int, proc: Path, serves: bool = True) -> bool | None:
    accounted: set[str] = set()
    connected: set[str] = set()
    listened: set[str] = set()
    served: set[str] = set()
    waiting: set[str] = set()
    for family in ("tcp", "tcp6"):
        for line in (proc / str(pid) / "net" / family).read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) < 10:
                return None
            port = fields[1].rsplit(":", 1)[-1]
            if fields[3] == "0A":
                listened.add(port)
            if fields[9] in sockets:
                accounted.add(fields[9])
                (served if fields[3] == "0A" else connected).add(port)
            elif fields[9] == "0" and fields[3] == "01":
                waiting.add(port)
    if connected | (waiting & served) if serves else connected & listened:
        return True
    if served and not serves:
        return None
    return False if accounted == sockets else None


def pipes_and_sockets(server: Path) -> tuple[set[str], set[str]]:
    links = descriptor_links(server / "fd")
    pipes = {link for link in links if link.startswith("pipe:[")}
    return pipes, {link[8:-1] for link in links if link.startswith("socket:[")}


def kernel_clients(pid: int, snap: Snapshot, proc: Path, serves: bool = True) -> bool | None:
    try:
        pipes, sockets = pipes_and_sockets(proc / str(pid))
        if pipes:
            return True if pipe_clients(pipes, pid, snap, proc) else None
        connected = tcp_clients(sockets, pid, proc, serves) if sockets else False
        if connected is not None:
            return connected
        internal = internal_sockets(pid, sockets, proc)
        return tcp_clients(sockets - internal, pid, proc, serves) if internal else None
    except OSError:
        return None


def pipe_peer(path: Path, expected: str, *, writing: bool) -> bool | None:
    try:
        descriptor = os.open(path, (os.O_WRONLY if writing else os.O_RDONLY) | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        return False if writing and exc.errno == errno.ENXIO else None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISFIFO(info.st_mode) or f"pipe:[{info.st_ino}]" != expected:
            return None
        poller = select.poll()
        poller.register(descriptor, select.POLLOUT if writing else select.POLLIN)
        mask = dict(poller.poll(0)).get(descriptor, 0)
        if mask & select.POLLNVAL or (not writing and mask & select.POLLERR):
            return None
        return not bool(mask & (select.POLLERR if writing else select.POLLHUP))
    finally:
        os.close(descriptor)


def stdio_clients(record: dict[str, Any], proc: Path) -> bool | None:
    target = record.get("identity")
    if not valid_identity(target) or not hasattr(select, "poll"):
        return None
    pid = target["pid"]
    expected = stdio_identity(pid, proc)
    if expected is None or expected != record.get("stdio") or identity(pid, proc) != target:
        return None
    try:
        server = proc / str(pid)
        peers = [pipe_peer(server / "fd" / str(fd), expected[str(fd)], writing=bool(fd)) for fd in (0, 1)]
        if any(peer is True for peer in peers):
            return True
        if any(peer is None for peer in peers):
            return None
        log = (server / "fd" / "2").readlink().as_posix()
        connected = reached(pid, descendants(pid, proc), proc, frozenset({*expected.values(), log}))
        if connected is not False:
            return connected
        if identity(pid, proc) != target or stdio_identity(pid, proc) != expected:
            return None
        return False
    except (OSError, KeyError, TypeError, ValueError, IndexError):
        return None


def reached(pid: int, inside: set[int], proc: Path, streams: frozenset[str] = frozenset()) -> bool | None:
    server = proc / str(pid)
    pipes, sockets = pipes_and_sockets(server)
    pipes -= streams
    sockets = {inode for inode in sockets if f"socket:[{inode}]" not in streams}
    held = held_elsewhere(server, pipes, frozenset(map(str, inside))) if pipes else False
    if held is not False:
        return held
    connected = tcp_clients(sockets, pid, proc) if sockets else False
    if connected is not None:
        return connected
    internal = internal_sockets(pid, sockets, proc)
    if internal is None:
        return None
    sockets -= internal
    tcp_listeners = {inode for inode in sockets if tcp_clients({inode}, pid, proc) is False}
    return unix_clients(sockets - tcp_listeners, server)


def descendants(pid: int, proc: Path) -> set[int]:
    found: set[int] = set()
    pending = children(pid, proc)
    while pending:
        found |= pending
        pending = {below for child in pending for below in children(child, proc)} - found
    return found


def children(pid: int, proc: Path) -> set[int]:
    tasks = (proc / str(pid) / "task").iterdir()
    return {int(child) for task in tasks for child in (task / "children").read_text().split()}


def undeclared_clients(pid: int, kind: str, proc: Path) -> bool | None:
    try:
        below = children(pid, proc)
        helpers = {
            child
            for child in below
            if kind == "codex-app-server" and (proc / str(child) / "comm").read_text().strip() == CODE_MODE_HELPER
        }
        if below != helpers or any(children(helper, proc) for helper in helpers):
            return True
        return reached(pid, helpers, proc)
    except (OSError, ValueError, IndexError):
        return None


def clients(record: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> bool | None:
    target = record.get("identity")
    if not valid_identity(target):
        return None
    if record.get("client_mode") == "stdio":
        return stdio_clients(record, proc)
    policy = POLICIES[record["kind"]]
    if policy.server and record.get("client_mode") is None:
        connected = undeclared_clients(target["pid"], record["kind"], proc)
    else:
        connected = kernel_clients(target["pid"], snap, proc, policy.server)
    if connected is not False:
        return connected
    if not policy.server or record.get("client_mode") == "stateless-http":
        return False
    try:
        report = json.loads((home / "owned-clients" / f"{record['id']}.json").read_text())
        if report["identity"] != target or type(report["count"]) is not int or report["count"] < 0:
            return None
        if report["count"]:
            return True
        age = time.time() - report["observed_at"]
        return False if 0 <= age <= 10 else None
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return None
