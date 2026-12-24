"""The new burst checks against the fixture as dev has it; lives only on a proof branch."""

import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import api_service
from scripts.swarm_ledger import ledger_server as server
from tests.swarm_ledger.test_server_backlog import listening  # noqa: F401


def test_the_burst_ledger_commits_without_the_runner_disk(listening: Any) -> None:  # noqa: F811
    assert server.repository.path.stat().st_dev == Path("/dev/shm").stat().st_dev


def test_a_closed_server_leaves_no_request_running(listening: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _, write_httpd, _, _ = listening
    arrived, answered = threading.Event(), threading.Event()

    def answer_late(handler: Any) -> None:
        arrived.set()
        time.sleep(0.3)
        answered.set()

    monkeypatch.setattr(api_service.WriteHandler, "do_GET", answer_late)
    connection = HTTPConnection("127.0.0.1", write_httpd.server_port, timeout=10)
    connection.request("GET", "/healthz")
    assert arrived.wait(10)
    connection.close()
    write_httpd.shutdown()
    write_httpd.server_close()
    assert answered.is_set()
