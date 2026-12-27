import http.server
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from socketserver import ThreadingMixIn
from typing import Any

from scripts.ci_lab import lease_api, scheduler
from scripts.hive import server
from scripts.swarm_ledger import ledger_server
from scripts.swarm_v2.api.server import serve
from tests.joined_server import JoinedServer, joined

ADDRESS = ("127.0.0.1", 0)


def closes_under_its_request_threads(handler: type[BaseHTTPRequestHandler], admin: Any, lab: Any) -> None:
    # ruleid: test-server-close-leaves-request-threads
    httpd = ThreadingHTTPServer(ADDRESS, handler)
    httpd.server_close()
    # ruleid: test-server-close-leaves-request-threads
    with http.server.ThreadingHTTPServer(ADDRESS, handler) as bound:
        bound.handle_request()
    # ruleid: test-server-close-leaves-request-threads
    servers = [ThreadingHTTPServer(ADDRESS, handler)]
    servers[0].server_close()
    # ruleid: test-server-close-leaves-request-threads
    made = server.make_server(admin, "127.0.0.1", 0)
    made.server_close()
    # ruleid: test-server-close-leaves-request-threads
    api = lease_api.serve("127.0.0.1", 0, lab, lab)
    api.server_close()
    # ruleid: test-server-close-leaves-request-threads
    routes = serve(lab, "127.0.0.1", 0)
    routes.server_close()
    # ruleid: test-server-close-leaves-request-threads
    for each in scheduler.listen(lab, lab, lab, lab, (0, 0, 0)):
        each.server_close()


def one_of_two_waits(handler: type[BaseHTTPRequestHandler]) -> None:
    # ok: test-server-close-leaves-request-threads
    first = ThreadingHTTPServer(ADDRESS, handler)
    first.daemon_threads = False
    # ruleid: test-server-close-leaves-request-threads
    second = ThreadingHTTPServer(ADDRESS, handler)
    first.server_close()
    second.server_close()


# ruleid: test-server-close-leaves-request-threads
class Counting(ThreadingHTTPServer):
    request_queue_size = 64


class Leaving(ThreadingMixIn, HTTPServer):
    # ruleid: test-server-close-leaves-request-threads
    daemon_threads = True


class Unblocked(ThreadingMixIn, HTTPServer):
    # ruleid: test-server-close-leaves-request-threads
    block_on_close = False


def a_joining_server_told_not_to_wait(handler: type[BaseHTTPRequestHandler]) -> None:
    httpd = JoinedServer(ADDRESS, handler)
    # ruleid: test-server-close-leaves-request-threads
    httpd.daemon_threads = True
    # ruleid: test-server-close-leaves-request-threads
    httpd.block_on_close = False


# ok: test-server-close-leaves-request-threads
class Waiting(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = False


def waits_for_its_request_threads(handler: type[BaseHTTPRequestHandler], admin: Any, lab: Any) -> None:
    # ok: test-server-close-leaves-request-threads
    httpd = JoinedServer(ADDRESS, handler)
    httpd.server_close()
    # ok: test-server-close-leaves-request-threads
    made = joined(server.make_server(admin, "127.0.0.1", 0))
    made.server_close()
    # ok: test-server-close-leaves-request-threads
    with joined(serve(lab, "127.0.0.1", 0)) as routes:
        routes.handle_request()
    # ok: test-server-close-leaves-request-threads
    for each in [joined(one) for one in scheduler.listen(lab, lab, lab, lab, (0, 0, 0))]:
        each.server_close()


def has_no_request_threads_or_joins_them_already(handler: type[BaseHTTPRequestHandler]) -> None:
    # ok: test-server-close-leaves-request-threads
    single = HTTPServer(ADDRESS, handler)
    single.server_close()
    # ok: test-server-close-leaves-request-threads
    ledger = ledger_server.ThreadingHTTPServer(ADDRESS, ledger_server.Handler)
    ledger.server_close()
