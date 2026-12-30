"""Live check that an opening of the installed bus that fails after it connected closes that connection. The server is a
stand in on this machine, so no message server is asked."""

import socket
import threading
from contextlib import suppress
from unittest.mock import patch

LIMIT_S = 5.0


def _serve(door: socket.socket, ended: threading.Event) -> None:
    """Answer the handshake of one client and note the end of its connection."""
    with suppress(OSError):
        peer, _ = door.accept()
        with peer, peer.makefile("rb") as lines:
            peer.sendall(b'INFO {"max_payload":1048576}\r\n')
            for line in lines:
                if line.startswith(b"PING"):
                    peer.sendall(b"PONG\r\n")
    ended.set()


def no_connection_left() -> bool:
    """Whether the failed opening raises its own error and the server sees its connection end while the error is held."""
    from scripts.events import nats
    from scripts.events.config import BusConfig

    first, ended = ConnectionAbortedError("the setup after the connection failed"), threading.Event()
    with (
        socket.create_server(("127.0.0.1", 0)) as door,
        patch.object(nats.request_counts, "attach", side_effect=first),
    ):
        threading.Thread(target=_serve, args=(door, ended), daemon=True).start()
        try:
            nats.open_bus(BusConfig(backend="nats", url=f"nats://127.0.0.1:{door.getsockname()[1]}"))
        except ConnectionAbortedError as error:
            return error is first and ended.wait(LIMIT_S)
    return False
