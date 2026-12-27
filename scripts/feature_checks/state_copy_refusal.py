"""Live check that the installed state copy command ends at the first ask, with the named refusal, when the message
server refuses its login the store. A stand in server on this machine refuses every request, so no real store is
reached. It runs in a process of its own, because the command drives an event loop of its own."""

import socketserver
import subprocess
import sys
import threading
import time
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


def _refusal(url: str) -> str:
    """The words the copy of one key ends with, or none when it ends as anything but a refusal."""
    from scripts.events import state_copy
    from scripts.events.config import BusConfig

    target = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    empty = state_copy.Room(0, None, 0, None)
    try:
        with patch.object(target, "entries", return_value={}), patch.object(target, "room", return_value=empty):
            state_copy.apply(BUCKET, state_copy.Source({"probe": b"{}"}, 0, 0), target)
    except state_copy.Refused as refusal:
        return str(refusal)
    except TimeoutError:
        return ""
    finally:
        target.close()
    return ""


def probe() -> bool:
    """Whether the refusal names the subject before the opening would have given up asking."""
    from scripts.events import nats_replicas

    with Server(("127.0.0.1", 0), Refusing) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started = time.monotonic()
        try:
            named = DENIED in _refusal(f"nats://127.0.0.1:{server.server_address[1]}")
        finally:
            server.shutdown()
    return named and time.monotonic() - started < nats_replicas.HEARD_S


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.state_copy_refusal"]
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
