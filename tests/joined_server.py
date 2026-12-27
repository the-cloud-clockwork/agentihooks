from http.server import ThreadingHTTPServer


class JoinedServer(ThreadingHTTPServer):
    """Closing it joins its request threads, so none outlives its test or imports a module mid flight."""

    daemon_threads = False


def joined(server: ThreadingHTTPServer) -> ThreadingHTTPServer:
    """The server a product function made, set to join its request threads when it closes."""
    server.daemon_threads = False
    return server
