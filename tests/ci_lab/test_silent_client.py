import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scripts.ci_lab import lease_api
from tests.joined_server import JoinedServer, joined
from tests.store_double import StoreDouble


def _control() -> ThreadingHTTPServer:
    return joined(lease_api.serve_control("127.0.0.1", 0, lease_api.ControlRoutes(StoreDouble(), "tok", lambda: 1000)))


def _plain() -> ThreadingHTTPServer:
    return JoinedServer(("127.0.0.1", 0), BaseHTTPRequestHandler)


@pytest.mark.feature("lab-control-routes")
@pytest.mark.parametrize("make", [_control, _plain], ids=["joined", "joined-server"])
def test_a_test_server_closes_beside_a_client_that_never_speaks(make: Callable[[], ThreadingHTTPServer]) -> None:
    server = make()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5):
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/", timeout=5)
        server.shutdown()
        closing = threading.Thread(target=server.server_close, daemon=True)
        closing.start()
        closing.join(10)
        assert not closing.is_alive()
