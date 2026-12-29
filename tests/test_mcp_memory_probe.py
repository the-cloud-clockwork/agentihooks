"""The memory and liveness probe of the shared MCP daemon: what it counts, what is a fault, and the real server."""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import mcp_memory_probe
from tests.joined_server import JoinedServer

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

GOOD = mcp_memory_probe.Reading("stateless", 30, 1_000, 12.0, 200.0, 1_000, 1_000)


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_budget_is_what_one_server_process_per_session_took() -> None:
    assert mcp_memory_probe.BUDGET_MB == 1_218
    assert mcp_memory_probe.LEVELS == (10, 30)
    assert mcp_memory_probe.REQUESTS == 1_000


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_latency_is_the_95th_percentile() -> None:
    assert mcp_memory_probe.p95([float(ms) for ms in range(101)]) == pytest.approx(95.0)


@pytest.mark.feature("mcp-daemon-memory-topology")
@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({}, []),
        ({"memory_mb": 1_217.9}, []),
        ({"memory_mb": 1_218.0}, ["stateless, 30 sessions: the server holds 1218 MiB, not below 1218"]),
        ({"memory_mb": None}, ["stateless, 30 sessions: the memory of the server cannot be read"]),
        ({"healthy": 999}, ["stateless, 30 sessions: /healthz answered 999 of 1000 requests"]),
    ],
)
def test_memory_at_the_budget_or_a_missed_health_answer_is_a_fault(
    change: dict[str, float | None], said: list[str]
) -> None:
    assert mcp_memory_probe.faults(GOOD._replace(**change)) == said


@pytest.fixture
def health() -> Iterator[tuple[JoinedServer, list[str]]]:
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(503 if len(asked) % 5 == 0 else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = JoinedServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, asked
    server.shutdown()
    server.server_close()


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_soak_counts_only_the_healthy_answers(health: tuple[JoinedServer, list[str]]) -> None:
    server, asked = health
    loaded = threading.Event()
    loaded.set()
    assert mcp_memory_probe.soak(server.server_port, 20, loaded) == (16, 20)
    assert asked == ["/healthz"] * 20


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_soak_lasts_as_long_as_the_load(health: tuple[JoinedServer, list[str]]) -> None:
    server, asked = health
    loaded = Mock(spec=threading.Event)
    loaded.is_set.side_effect = [False, False, True]
    assert mcp_memory_probe.soak(server.server_port, 2, loaded) == (4, 4)
    assert len(asked) == 4


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_first_health_request_without_a_reply_ends_the_soak() -> None:
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        assert mcp_memory_probe.soak(silent.getsockname()[1], 1_000, threading.Event()) == (0, 1)


@pytest.mark.feature("mcp-daemon-memory-topology")
@pytest.mark.parametrize(("healthy", "code"), [(1_000, 0), (0, 1)])
def test_the_command_prints_each_reading_and_exits_with_the_faults(
    healthy: int, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(mcp_memory_probe, "measure", lambda: [GOOD._replace(healthy=healthy)])
    assert mcp_memory_probe.main() == code
    said = capsys.readouterr().out
    assert "| stateless | 30 | 200.0 MiB | 1,218 MiB | 12.0 ms | 1000 |" in said
    assert ("FAULT" in said) == bool(code)


@pytest.fixture(scope="module")
def real() -> list[mcp_memory_probe.Reading]:
    readings = mcp_memory_probe.measure()
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(folder, "mcp-memory-topology.md").write_text(mcp_memory_probe.report(readings) + "\n")
    return readings


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_real_daemon_stays_below_the_budget_with_10_and_with_30_sessions(
    real: list[mcp_memory_probe.Reading],
) -> None:
    assert [(one.mode, one.sessions, one.requests) for one in real] == [
        (mode, sessions, 1_000) for mode in ("stateless", "stateful") for sessions in (10, 30)
    ]
    assert all(one.memory_mb and one.memory_mb < mcp_memory_probe.BUDGET_MB and one.p95_ms > 0 for one in real)


@pytest.mark.feature("mcp-daemon-memory-topology")
def test_the_real_daemon_answers_every_health_request_of_the_soak(real: list[mcp_memory_probe.Reading]) -> None:
    assert all(one.healthy == one.asked >= 1_000 for one in real), real
