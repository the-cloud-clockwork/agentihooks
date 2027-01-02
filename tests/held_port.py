"""The port a test hands to its server, held from the moment it is chosen; for scripts without pytest too."""

import socket
from collections.abc import Iterable

_held: list[socket.socket] = []


def reserve_port(options: Iterable[int] = (socket.SO_REUSEADDR,)) -> socket.socket:
    """A socket on a free port, for a caller that ends the hold itself; no options keep every server off the port.

    It is bound and never listens: a bind to port 0 skips the port in every process, while a server that sets
    SO_REUSEADDR still binds it.
    """
    hold = socket.socket()
    for option in options:
        hold.setsockopt(socket.SOL_SOCKET, option, 1)
    hold.bind(("127.0.0.1", 0))
    return hold


def held_port() -> int:
    """A port held until this process ends: closed to clients until a server of the test listens on it."""
    _held.append(reserve_port())
    return int(_held[-1].getsockname()[1])
