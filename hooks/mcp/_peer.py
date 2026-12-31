"""The process that opened the loopback connection a request came in on.

A header is a claim any local process can make. The kernel's socket table is not: it names the process that holds the
other end, so a tool that must not trust a claim asks here.
"""

import os
import threading
from contextlib import suppress
from ipaddress import IPv6Address, ip_address
from pathlib import Path

from scripts.port_owner import holds, rows

PROC = Path("/proc")
_PASS = threading.Lock()
_FOUND: dict[str, int] = {}
LOOPBACK = {
    "0100007F": "127.0.0.1",
    "0" * 24 + "01000000": "::1",
    "0" * 16 + "FFFF00000100007F": "127.0.0.1",
}
Endpoint = tuple[str, int]


def _end(address: str) -> tuple[str, int]:
    host, _, port = address.partition(":")
    return host, int(port, 16)


def _endpoint(endpoint: Endpoint) -> Endpoint:
    address = ip_address(endpoint[0])
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return str(address), endpoint[1]


def _sockets(server: int, proc: Path) -> dict[tuple[Endpoint, Endpoint], str]:
    found: dict[tuple[Endpoint, Endpoint], str] = {}
    for table in ("tcp", "tcp6"):
        for row in rows(proc / "net" / table):
            fields = row.split()
            (local, client), (remote, port) = _end(fields[1]), _end(fields[2])
            if port == server and local in LOOPBACK and remote in LOOPBACK and fields[9] != "0":
                found.setdefault(((LOOPBACK[local], client), (LOOPBACK[remote], port)), f"socket:[{fields[9]}]")
    return found


def _open(pid: Path) -> set[str]:
    """What the open files of a process point to, less those it closes meanwhile."""
    found: set[str] = set()
    with suppress(OSError):
        for entry in (pid / "fd").iterdir():
            with suppress(OSError):
                found.add(os.readlink(entry))
    return found


def _holders(sockets: frozenset[str], proc: Path) -> dict[str, int]:
    """The lowest pid that holds each of these sockets, from one pass over the processes."""
    found: dict[str, int] = {}
    for pid in sorted((int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()), reverse=True):
        found.update(dict.fromkeys(_open(proc / str(pid)) & sockets, pid))
    return found


def holder(client: Endpoint, server: Endpoint, proc: Path = PROC) -> int:
    """The lowest pid that holds the socket between the loopback endpoints, 0 when none is found.

    One pass finds the callers of every open connection to the server, so many that ask at once wait for one pass. A
    pid found earlier counts only while it still holds the socket.
    """
    try:
        connection = (_endpoint(client), _endpoint(server))
    except ValueError:
        return 0
    sockets = _sockets(server[1], proc)
    target = sockets.get(connection)
    if target is None:
        return 0
    with _PASS:
        pid = _FOUND.get(target, 0)
        if not pid or not holds(proc / str(pid), target):
            found = _holders(frozenset(sockets.values()), proc)
            _FOUND.clear()
            _FOUND.update(found)
            pid = found.get(target, 0)
        return pid


def caller_pid() -> int:
    """The process that sent the current HTTP request, 0 outside a request or when it is not on this machine."""
    from fastmcp.server.dependencies import get_http_request

    try:
        scope = get_http_request().scope
    except RuntimeError:
        return 0
    client, server = scope.get("client"), scope.get("server")
    return holder(client, server) if client and server else 0


def environment(pid: int, names: tuple[str, ...], proc: Path = PROC) -> dict[str, str]:
    """The named variables the process was started with; the rest of its environment is never returned."""
    try:
        raw = (proc / str(pid) / "environ").read_bytes()
    except OSError:
        return {}
    pairs = (item.partition(b"=") for item in raw.split(b"\0"))
    return {
        name.decode(): value.decode(errors="replace")
        for name, _, value in pairs
        if name.decode(errors="replace") in names
    }


def _holds_quick_master_seat(pid: int, sessions: list[str]) -> bool:
    from scripts.quick import member
    from scripts.quick.layout import MASTER

    names = (member.DIR_ENV, member.SEAT_ENV, "HERDR_PANE_ID", "AGENTIHOOKS_HOME", "HOME")
    found = member.find(environment(pid, names))
    return bool(found and found.seat.seat == MASTER and found.seat.session_id in sessions)


def holds_quick_seat(pid: int) -> bool:
    """Whether the process behind *pid* is bound to any quick swarm seat at all, master or not."""
    from scripts.quick import member

    names = (member.DIR_ENV, member.SEAT_ENV, "HERDR_PANE_ID", "AGENTIHOOKS_HOME", "HOME")
    return member.find(environment(pid, names)) is not None


def holds_master_seat() -> bool:
    """Whether the calling process is a master session: launched as one, seated as one since, or a quick swarm's."""
    from hooks.context.broadcast import live_session_ids
    from hooks.context.master_coding import MASTER_TASK, seat_path
    from hooks.context.swarm_pin import IDENTITY, nested

    pid = caller_pid()
    if not pid:
        return False
    sessions = live_session_ids(pid)
    launched = environment(pid, IDENTITY)
    if launched.get("AGENTIHOOKS_SWARM") and MASTER_TASK.fullmatch(launched.get("AGENTIHOOKS_SWARM_TASK", "")):
        if sessions and not nested(launched, pid):
            return True
    return any(seat_path(session).is_file() for session in sessions) or _holds_quick_master_seat(pid, sessions)
