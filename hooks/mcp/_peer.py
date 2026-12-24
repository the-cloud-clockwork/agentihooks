"""The process that opened the loopback connection a request came in on.

A header is a claim any local process can make. The kernel's socket table is not: it names the process that holds the
other end, so a tool that must not trust a claim asks here.
"""

import os
from pathlib import Path

PROC = Path("/proc")
LOOPBACK = frozenset({"0100007F", "0" * 24 + "01000000", "0" * 16 + "FFFF00000100007F"})


def _end(address: str) -> tuple[str, int]:
    host, _, port = address.partition(":")
    return host, int(port, 16)


def _rows(table: Path) -> list[str]:
    try:
        return table.read_text().splitlines()[1:]
    except OSError:
        return []


def _inode(client: int, server: int, proc: Path) -> str:
    for table in ("tcp", "tcp6"):
        for row in _rows(proc / "net" / table):
            fields = row.split()
            (local, local_port), (remote, remote_port) = _end(fields[1]), _end(fields[2])
            if (local_port, remote_port) == (client, server) and {local, remote} <= LOOPBACK:
                return fields[9]
    return ""


def _holds(pid: Path, target: str) -> bool:
    try:
        return any(os.readlink(entry) == target for entry in (pid / "fd").iterdir())
    except OSError:
        return False


def holder(client: int, server: int, proc: Path = PROC) -> int:
    """The lowest pid that holds the socket from port client to port server on loopback, 0 when none is found."""
    inode = _inode(client, server, proc)
    if inode in ("", "0"):
        return 0
    pids = (int(entry.name) for entry in proc.iterdir() if entry.name.isdigit() and _holds(entry, f"socket:[{inode}]"))
    return min(pids, default=0)


def caller_pid() -> int:
    """The process that sent the current HTTP request, 0 outside a request or when it is not on this machine."""
    from fastmcp.server.dependencies import get_http_request

    try:
        scope = get_http_request().scope
    except RuntimeError:
        return 0
    client, server = scope.get("client"), scope.get("server")
    return holder(client[1], server[1]) if client and server else 0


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

    names = (member.DIR_ENV, member.SEAT_ENV, "HERDR_PANE_ID")
    own = {name: value for name, value in os.environ.items() if name not in names}
    found = member.find({**own, **environment(pid, names)})
    return bool(found and found.seat.seat == MASTER and found.seat.session_id in sessions)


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
