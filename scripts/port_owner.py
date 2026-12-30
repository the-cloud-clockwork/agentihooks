"""Who listens on a port where the containers of one pod share the ports but not the processes."""

from __future__ import annotations

import errno
import os
import socket
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

PROC = Path("/proc")
LISTEN = "0A"
LOOPBACKS = ("127.0.0.1", "::1")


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


def _bind(address: str, port: int, options: tuple[int, ...]) -> socket.socket:
    six = ":" in address
    bound = socket.socket(socket.AF_INET6 if six else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if six:
            bound.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        for option in (socket.SO_REUSEPORT, *options):
            bound.setsockopt(socket.SOL_SOCKET, option, 1)
        bound.bind((address, port))
    except OSError:
        bound.close()
        raise
    return bound


def bound(port: int, addresses: Iterable[str], *options: int) -> list[socket.socket]:
    """The port of each address this machine has, bound for this user alone.

    The kernel refuses it to every other user, listening or not; a process of this user binds it too by the same option.
    """
    found: list[socket.socket] = []
    for address in addresses:
        try:
            found.append(_bind(address, port, options))
        except OSError as error:
            if error.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                continue
            for held in found:
                held.close()
            if error.errno != errno.EADDRINUSE:
                raise
            raise Taken(foreign(port) or f"port {port} is already bound") from error
    if not found:
        raise OSError(errno.EADDRNOTAVAIL, f"no address to bind port {port} on")
    return found
