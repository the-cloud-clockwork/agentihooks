"""Live check that the installed ledger server answers its heap read as it should: tracing off without the setting, the
largest allocation places with it, a refusal without a sign in. A stand in ledger with a credential of its own is asked
over HTTP, in a process of its own, because tracing covers the whole process."""

import http.client
import json
import os
import subprocess
import sys
import threading
import tracemalloc
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.swarm import naming

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
SLUG = "probe"
PAGE = "probe-page"
AGENT = naming.build("engineer", "a1b2c3", 1)
OWN_SETTINGS = ("AGENTIHOOKS_", "LEDGER_", "SWARM_")


def _asked(port: int, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection(HOST, port, timeout=SECONDS)
    try:
        connection.request("GET", f"/api/v1/ledgers/{SLUG}/heap", headers=headers)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        connection.close()


def _answers(port: int, signed: dict[str, str]) -> bool:
    """Whether the read says off, then names places once the setting starts tracing, and refuses an unsigned caller."""
    from scripts.swarm_ledger import heap_snapshot

    heap_snapshot.start({})
    status, off = _asked(port, signed)
    if status != 200 or off["data"]["tracing"] or "places" in off["data"]:
        return False
    heap_snapshot.start({heap_snapshot.SETTING: "1"})
    status, on = _asked(port, signed)
    refused, _ = _asked(port, {})
    return status == 200 and bool(on["data"].get("places")) and refused == 403


def probe() -> bool:
    """Whether a server on a free port with the installed request code answers the read as it should."""
    from scripts.swarm_ledger import composition, ledger_server

    composition.wire()
    ledger = SimpleNamespace(exists=SLUG.__eq__, token={SLUG: PAGE}.get)
    signed = {"X-Ledger-Token": ledger_server.authority.agent_token(PAGE, SLUG, AGENT), "X-Ledger-Agent": AGENT}
    server = ledger_server.ThreadingHTTPServer((HOST, 0), ledger_server.Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with patch.multiple(ledger_server, repository=ledger, ALLOWED_HOSTS={f"{HOST}:{port}"}):
            return _answers(port, signed)
    finally:
        tracemalloc.stop()
        server.shutdown()
        server.server_close()


def holds() -> bool:
    """The probe, run in its own process under none of the session's ledger settings."""
    with TemporaryDirectory() as folder:
        env = {name: value for name, value in os.environ.items() if not name.startswith(OWN_SETTINGS)}
        env |= {"LEDGER_DIR": folder, "AGENTIHOOKS_HOME": folder}
        command = [sys.executable, "-m", "scripts.feature_checks.ledger_heap_read"]
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
