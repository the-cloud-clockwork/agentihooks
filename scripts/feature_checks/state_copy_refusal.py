"""Live check that the installed state copy command ends at the first ask, with the named refusal, when the message
server refuses its login the store. A stand in server on this machine refuses every request, so no real store is
reached. It runs in a process of its own, because the command drives an event loop of its own."""

import io
import socketserver
import subprocess
import sys
import threading
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
BUCKET = "routing"
DENIED = f"$JS.API.STREAM.CREATE.KV_{BUCKET}"
INFO = b'INFO {"server_id": "probe", "version": "2.11.0", "proto": 1, "max_payload": 1048576, "headers": true}\r\n'


class Refusing(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(INFO)
        while line := self.rfile.readline():
            verb, *rest = line.decode().split()
            if verb == "PING":
                self.wfile.write(b"PONG\r\n")
            elif verb in ("PUB", "HPUB"):
                self.rfile.read(int(rest[-1]) + 2)
                self.wfile.write(f"-ERR 'Permissions Violation for Publish to \"{rest[0]}\"'\r\n".encode())


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True


def _ended(url: str) -> bool:
    """Whether the copy of one key ends with exit code 2 and the named refusal, after a single ask."""
    from scripts.events import state_copy
    from scripts.events.config import BusConfig

    target = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    err = io.StringIO()
    try:
        with (
            patch.object(state_copy, "read_redis", return_value=state_copy.Source({"probe": b"{}"}, 0, 0)),
            patch.object(target, "entries", return_value={}),
            patch.object(target, "room", return_value=state_copy.Room(0, None, 0, None)),
            redirect_stderr(err),
        ):
            code = state_copy.run([BUCKET], "apply", None, target, {})
    except TimeoutError:
        return False
    finally:
        target.close()
    last = err.getvalue().splitlines()[-1]
    named = last.startswith(f"state-copy: refused {BUCKET}: ") and DENIED in last
    return code == 2 and named and target.violations.subjects == [DENIED.lower()]


def probe() -> bool:
    """Whether the command ends as it should against a server that refuses it."""
    with Server(("127.0.0.1", 0), Refusing) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return _ended(f"nats://127.0.0.1:{server.server_address[1]}")
        finally:
            server.shutdown()


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.state_copy_refusal"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
