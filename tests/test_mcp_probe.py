"""The load probe of the MCP daemon: a server that answers is clean, one that drops requests or swells is a fault."""

from __future__ import annotations

import itertools
import os
import socket
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import cast

import pytest

from scripts import mcp_daemon, mcp_probe
from scripts.profiles import certify
from tests.joined_server import JoinedServer

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


class Server(JoinedServer):
    request_queue_size = max(mcp_probe.LEVELS)
    drop_every = 0
    count = itertools.count(1)
    callers: Counter[str] = Counter()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def do_POST(self) -> None:
        server = cast(Server, self.server)
        self.rfile.read(int(self.headers["Content-Length"]))
        server.callers[self.headers[mcp_probe.CALLER]] += 1
        dropped = server.drop_every and next(server.count) % server.drop_every == 0
        body = b"" if dropped else b'data: {"result": {"tools": []}}'
        self.send_response(500 if dropped else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[Server]:
    made = Server(("127.0.0.1", 0), Handler)
    made.count, made.callers = itertools.count(1), Counter()
    threading.Thread(target=made.serve_forever, daemon=True).start()
    yield made
    made.shutdown()
    made.server_close()


def _target(server: Server, pid: int | None = None) -> mcp_probe.Target:
    return mcp_probe.Target("127.0.0.1", server.server_port, "/mcp", pid or os.getpid())


@pytest.mark.feature("mcp-daemon-probe")
def test_every_request_is_sent_once_and_each_connection_is_its_own_caller(server: Server) -> None:
    reading = mcp_probe.probe(_target(server), 4, 10)
    assert (reading.requests, reading.failed) == (10, 0)
    assert sorted(server.callers.values()) == [2, 2, 3, 3]
    assert mcp_probe.faults(reading, limit_mb=1_000_000) == []


@pytest.mark.feature("mcp-daemon-probe")
def test_an_unanswered_request_is_a_fault(server: Server) -> None:
    server.drop_every = 5
    reading = mcp_probe.probe(_target(server), 2, 10)
    assert mcp_probe.faults(reading, limit_mb=1_000_000) == ["2 connections: 2 of 10 requests went unanswered"]


@pytest.mark.feature("mcp-daemon-probe")
def test_a_closed_port_answers_nothing() -> None:
    reading = mcp_probe.probe(mcp_probe.Target("127.0.0.1", 9, "/mcp", os.getpid()), 2, 4)
    assert reading.failed == 4


@pytest.mark.feature("mcp-daemon-probe")
def test_the_stub_holds_every_connection_of_a_level_before_it_accepts_one() -> None:
    with Server(("127.0.0.1", 0), Handler) as waiting:
        address = ("127.0.0.1", waiting.server_port)
        opened = [socket.create_connection(address, timeout=1) for _ in range(max(mcp_probe.LEVELS))]
        for connection in opened:
            connection.close()


@pytest.mark.feature("mcp-daemon-probe")
@pytest.mark.parametrize(
    ("memory", "said"),
    [
        (256.0, []),
        (257.0, ["10 connections: the server holds 257 MB, over 256"]),
        (None, ["10 connections: the memory of the server cannot be read"]),
    ],
)
def test_memory_over_the_limit_or_unread_is_a_fault(memory: float | None, said: list[str]) -> None:
    assert mcp_probe.faults(mcp_probe.Reading(10, 1_000, 0, 1.0, 2.0, memory)) == said


@pytest.mark.feature("mcp-daemon-probe")
def test_the_command_probes_both_levels_and_exits_with_the_faults(
    server: Server, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mcp_probe.main(_target(server), limit_mb=1_000_000) == 0
    assert sum(server.callers.values()) == 2_000 and len(server.callers) == 40
    assert " 10 connections  1000 requests" in capsys.readouterr().out
    server.drop_every = 100
    assert mcp_probe.main(_target(server), limit_mb=1_000_000) == 1
    assert "FAULT: 30 connections" in capsys.readouterr().out


@pytest.mark.feature("mcp-daemon-probe")
def test_the_daemon_command_probes_the_process_its_pidfile_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[mcp_probe.Target] = []
    monkeypatch.setattr(mcp_probe, "main", lambda target: asked.append(target) or 7)
    monkeypatch.setattr(mcp_daemon, "resolve_backend", lambda: "pidfile")
    monkeypatch.setattr(mcp_daemon, "read_pidfile", lambda: {"pid": os.getpid()})
    monkeypatch.setattr(mcp_daemon, "pid_alive", lambda pid: pid == os.getpid())
    monkeypatch.setattr(mcp_daemon, "configured_port", lambda: 4321)
    assert mcp_daemon.main("probe", "python", str(tmp_path)) == 7
    assert [(target.port, target.path, target.pid) for target in asked] == [(4321, "/mcp", os.getpid())]


@pytest.mark.feature("mcp-daemon-probe")
def test_the_real_server_answers_the_probe_within_its_memory(tmp_path: Path) -> None:
    kept = {name: value for name, value in os.environ.items() if name not in ("ALLOWED_TOOLS", "MCP_CATEGORIES")}
    with certify.serving({**kept, "AGENTIHOOKS_HOME": str(tmp_path)}, tmp_path / "log") as (port, pid):
        reading = mcp_probe.probe(mcp_probe.Target("127.0.0.1", port, "/mcp", pid), 10, 100)
    assert mcp_probe.faults(reading) == []
