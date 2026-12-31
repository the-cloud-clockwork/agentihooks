from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from hooks.lifecycle.liveness import Snapshot
from hooks.lifecycle.owned_records import POLICIES, atomic, identity, record_path, state_home, valid_identity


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


def tcp_clients(sockets: set[str], pid: int, proc: Path) -> bool | None:
    accounted: set[str] = set()
    for family in ("tcp", "tcp6"):
        for line in (proc / str(pid) / "net" / family).read_text().splitlines()[1:]:
            fields = line.split()
            if len(fields) < 10:
                return None
            if fields[9] in sockets:
                accounted.add(fields[9])
                if fields[3] != "0A":
                    return True
    return False if accounted == sockets else None


def kernel_clients(pid: int, snap: Snapshot, proc: Path) -> bool | None:
    try:
        links = {item.readlink().as_posix() for item in (proc / str(pid) / "fd").iterdir()}
        pipes = {link for link in links if link.startswith("pipe:[")}
        sockets = {link[8:-1] for link in links if link.startswith("socket:[")}
        if pipes:
            return True if pipe_clients(pipes, pid, snap, proc) else None
        return tcp_clients(sockets, pid, proc) if sockets else False
    except OSError:
        return None


def clients(record: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> bool | None:
    target = record.get("identity")
    if not valid_identity(target):
        return None
    connected = kernel_clients(target["pid"], snap, proc)
    if connected is not False:
        return connected
    policy = POLICIES[record["kind"]]
    if not policy.server or record.get("client_mode") == "stateless-http":
        return False
    try:
        report = json.loads((home / "owned-clients" / f"{record['id']}.json").read_text())
        if report["identity"] != target or type(report["count"]) is not int or report["count"] < 0:
            return None
        if report["count"]:
            return True
        age = snap.now - report["observed_at"]
        return False if 0 <= age <= 10 else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
