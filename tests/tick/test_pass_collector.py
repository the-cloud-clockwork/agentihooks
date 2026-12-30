"""A finished pass reaches the collector, and a collector that never answers holds neither the pass nor the exit."""

import os
import socket
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import IO

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
PASS_END = b"agentihooks.swarm.tick.pass.end"
HELD_S = 10.0
FREE_S = 5.0
EXIT_S = 20.0
PASSES = """
import sys
import time

from hooks.observability import otel
from scripts.tick import metrics

otel.FLUSH_TIMEOUT_SEC = float(sys.argv[1])


def finish() -> None:
    started = time.monotonic()
    metrics.pass_finished("probe", {"outcome": "success", "wall_s": 2.0, "end_ms": 1700000000500})
    print(time.monotonic() - started, flush=True)


finish()
sys.stdin.readline()
finish()
"""


@contextmanager
def _passes(tmp_path: Path, port: int, flush_s: float) -> Generator[subprocess.Popen[str], None, None]:
    """Run a process that finishes one pass, waits for a line, finishes another and ends normally."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_", "OTEL_"))}
    env |= {
        "AGENTIHOOKS_HOME": str(tmp_path / "home"),
        "AGENTIHOOKS_OTLP_ENDPOINT": f"http://127.0.0.1:{port}",
        "AGENTIHOOKS_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_TIMEOUT": "60",
    }
    root = ROOT.parent if ROOT.name == "mutants" else ROOT
    process = subprocess.Popen(
        [sys.executable, "-c", PASSES, str(flush_s)],
        cwd=root,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        yield process
    finally:
        process.kill()
        process.communicate()


def _pipes(process: subprocess.Popen[str]) -> tuple[IO[str], IO[str]]:
    assert process.stdin is not None and process.stdout is not None
    return process.stdin, process.stdout


@pytest.fixture
def silent() -> Generator[socket.socket, None, None]:
    """A collector that takes a connection and never answers it."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(30)
        yield server


@pytest.mark.wall_clock
@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_a_collector_that_never_answers_holds_no_pass(tmp_path: Path, silent: socket.socket) -> None:
    with _passes(tmp_path, silent.getsockname()[1], HELD_S) as process:
        asked, told = _pipes(process)
        first = float(told.readline())
        connection, _ = silent.accept()
        with connection:
            asked.write("\n")
            asked.flush()
            second = float(told.readline())
    assert max(first, second) < FREE_S


@pytest.mark.wall_clock
@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_a_collector_that_never_answers_does_not_hold_the_exit(tmp_path: Path, silent: socket.socket) -> None:
    with _passes(tmp_path, silent.getsockname()[1], 1.0) as process:
        asked, told = _pipes(process)
        told.readline()
        connection, _ = silent.accept()
        with connection:
            asked.write("\n")
            asked.flush()
            told.readline()
            assert process.wait(EXIT_S) == 0


@pytest.mark.feature("swarm-controller-pass-telemetry")
def test_a_finished_pass_reaches_the_collector_before_the_next_export_is_due(tmp_path: Path) -> None:
    arrived = threading.Event()

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            if self.path == "/v1/metrics" and PASS_END in body:
                arrived.set()

    with HTTPServer(("127.0.0.1", 0), Collector) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with _passes(tmp_path, server.server_port, 1.0):
                assert arrived.wait(30)
        finally:
            server.shutdown()
