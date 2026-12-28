"""Who listens on a port where the containers of one pod share the ports but not the processes."""

from __future__ import annotations

import os
from pathlib import Path

PROC = Path("/proc")
LISTEN = "0A"


class Taken(OSError):
    """A port with a listener outside this container; nothing is sent to it."""


def rows(table: Path) -> list[str]:
    try:
        return table.read_text().splitlines()[1:]
    except OSError:
        return []


def holds(pid: Path, target: str) -> bool:
    try:
        return any(os.readlink(entry) == target for entry in (pid / "fd").iterdir())
    except OSError:
        return False


def _listeners(port: int) -> dict[str, str]:
    """The user of each listener on the port, on any address, by the inode of its socket."""
    found = (row.split() for table in ("tcp", "tcp6") for row in rows(PROC / "net" / table))
    return {row[9]: row[7] for row in found if row[3] == LISTEN and int(row[1].rpartition(":")[2], 16) == port}


def foreign(port: int) -> str:
    """Names a listener on the port that no process of this container holds, "" when there is none.

    One that closed while the processes were read is no longer a listener and does not count.
    """
    found = _listeners(port)
    if not found:
        return ""
    processes = [entry for entry in PROC.iterdir() if entry.name.isdigit()]
    ours = {inode for inode in found if any(holds(entry, f"socket:[{inode}]") for entry in processes)}
    outside = (found.keys() - ours) & _listeners(port).keys()
    return f"port {port} is held by user {found[min(outside)]} outside this container" if outside else ""
