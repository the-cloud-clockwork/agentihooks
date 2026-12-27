from http.server import ThreadingHTTPServer


class JoinedServer(ThreadingHTTPServer):
    # Non daemon request threads are joined by server_close, so none outlives its test and imports a module mid flight.
    daemon_threads = False


def joined(server: ThreadingHTTPServer) -> ThreadingHTTPServer:
    """The server a product function made, set to join its request threads when it closes."""
    server.daemon_threads = False
    return server
