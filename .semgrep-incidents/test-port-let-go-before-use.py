import socket
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer

from scripts.swarm.seat_words_smoke import free_port
from tests.held_port import held_port, reserve_port

KEPT: list[socket.socket] = []


def picked() -> int:
    with socket.socket() as probe:
        # ruleid: test-port-let-go-before-use
        probe.bind(("127.0.0.1", 0))
        # ruleid: test-port-let-go-before-use
        return probe.getsockname()[1]


def picked_while_listening() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        # ruleid: test-port-let-go-before-use
        return int(probe.getsockname()[1])


def test_started_after_the_block() -> None:
    with socket.socket() as probe:
        # ruleid: test-port-let-go-before-use
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    subprocess.run(["server", str(port)], check=True)


def test_started_after_the_close() -> None:
    probe = socket.socket()
    # ruleid: test-port-let-go-before-use
    probe.bind(("", 0))
    port = probe.getsockname()[1]
    probe.close()
    subprocess.run(["server", str(port)], check=True)


def test_two_at_once() -> None:
    with socket.socket() as one, socket.socket() as two:
        for free in (one, two):
            # ruleid: test-port-let-go-before-use
            free.bind(("127.0.0.1", 0))
        ports = [one.getsockname()[1], two.getsockname()[1]]
    subprocess.run(["server", *map(str, ports)], check=True)


def test_a_picker_of_the_product() -> None:
    # ruleid: test-port-let-go-before-use
    subprocess.run(["server", str(free_port())], check=True)


def closed_server() -> str:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    # ruleid: test-port-let-go-before-use
    port = server.server_address[1]
    server.server_close()
    return f"http://127.0.0.1:{port}"


def test_a_server_opened_again() -> None:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    # ruleid: test-port-let-go-before-use
    port = server.server_port
    server.server_close()
    again = HTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    again.server_close()


def test_a_server_used_while_open() -> None:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    # ok: test-port-let-go-before-use
    port = server.server_address[1]
    subprocess.run(["client", str(port)], check=True)
    server.server_close()


def test_a_closed_server_asked_in_an_assert() -> None:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    # ruleid: test-port-let-go-before-use
    port = server.server_port
    server.server_close()
    assert subprocess.call(["client", f"http://127.0.0.1:{port}"]) == 1


def test_the_port_of_a_closed_server_stays_out_of_the_log(log: str) -> None:
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    # ok: test-port-let-go-before-use
    port = server.server_address[1]
    server.server_close()
    for leak in (f":{port}", "key"):
        assert leak not in log


def returned() -> socket.socket:
    hold = socket.socket()
    # ok: test-port-let-go-before-use
    hold.bind(("127.0.0.1", 0))
    return hold


def kept() -> int:
    hold = socket.socket()
    # ok: test-port-let-go-before-use
    hold.bind(("127.0.0.1", 0))
    KEPT.append(hold)
    # ok: test-port-let-go-before-use
    return hold.getsockname()[1]


def test_a_listener_of_its_own() -> None:
    with socket.socket() as silent:
        # ok: test-port-let-go-before-use
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        subprocess.run(["client", str(silent.getsockname()[1])], check=True)


def test_a_held_port() -> None:
    # ok: test-port-let-go-before-use
    subprocess.run(["server", str(held_port())], check=True)
    with reserve_port() as hold:
        # ok: test-port-let-go-before-use
        subprocess.run(["server", str(hold.getsockname()[1])], check=True)
