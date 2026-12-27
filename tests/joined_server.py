from contextlib import suppress
from http.server import ThreadingHTTPServer
from socket import SHUT_RD, socket
from typing import Any


class JoinedServer(ThreadingHTTPServer):
    """Closing it joins its request threads, so none outlives its test or imports a module mid flight."""

    daemon_threads = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        joined(self)


def joined(server: ThreadingHTTPServer) -> ThreadingHTTPServer:
    """Have closing the server join its request threads, once every connection it took reads as ended: a client that
    never speaks, such as one an ended test left on this port, would hold that join for ever."""
    server.daemon_threads = False
    accept, close = server.get_request, server.server_close
    taken: list[socket] = []

    def get_request() -> tuple[socket, Any]:
        request, address = accept()
        taken.append(request)
        return request, address

    def server_close() -> None:
        for request in taken:
            with suppress(OSError):
                request.shutdown(SHUT_RD)
        close()

    vars(server).update(get_request=get_request, server_close=server_close)
    return server
