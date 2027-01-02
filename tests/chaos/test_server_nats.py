import errno
import socket
from pathlib import Path

import pytest

from tests.chaos.server import NatsServer
from tests.events.nats_server import binary


def _refused(port: int) -> bool:
    with socket.socket() as other:
        try:
            other.bind(("127.0.0.1", port))
        except OSError as error:
            assert error.errno == errno.EADDRINUSE
            return True
    return False


def test_the_port_of_the_chaos_server_stays_its_own_before_it_starts_and_over_a_restart(tmp_path: Path) -> None:
    server = NatsServer(tmp_path / "store", tmp_path / "nats.log", binary())
    port = server.port

    assert _refused(port)
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        for _ in range(2):
            server.start()
            with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
                assert client.recv(5, socket.MSG_WAITALL) == b"INFO "
            server.kill()
            assert _refused(port)
    finally:
        server.stop()
