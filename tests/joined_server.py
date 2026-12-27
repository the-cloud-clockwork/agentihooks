from http.server import ThreadingHTTPServer


class JoinedServer(ThreadingHTTPServer):
    """Closing it joins its request threads, so none outlives its test or imports a module mid flight."""

    daemon_threads = False


def joined(server: ThreadingHTTPServer) -> ThreadingHTTPServer:
    server.daemon_threads = False
    return server
