from __future__ import annotations

import contextlib
import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from scripts.swarm import github_reads


class Sink(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "application/protobuf")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


def children() -> list[dict[str, Any]]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            name, tail = (entry / "stat").read_text().rsplit(")", 1)
        except (FileNotFoundError, ProcessLookupError):
            continue
        fields = tail.split()
        if int(fields[1]) == os.getpid():
            found.append(
                {
                    "pid": int(entry.name),
                    "name": name.partition("(")[2],
                    "state": fields[0],
                    "group": int(fields[2]),
                    "session": int(fields[3]),
                    "exit": int(fields[49]),
                }
            )
    return found


def main(client: str, home: str) -> None:
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "could not isolate adopted telemetry helpers")
    server = HTTPServer(("127.0.0.1", 0), Sink)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    environment = {
        "HOME": home,
        "GH_CONFIG_DIR": str(Path(home) / "gh"),
        "GH_TELEMETRY": "enabled",
        "GH_TELEMETRY_SAMPLE_RATE": "100",
        "GH_TELEMETRY_ENDPOINT_URL": f"http://127.0.0.1:{server.server_port}",
    }

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run([client, *argv[1:]], **options)

    try:
        result = github_reads.rest(
            "probe", ["version"], run, env=environment, capture_output=True, text=True, timeout=5
        )
        deadline = time.monotonic() + 4
        found = children()
        while any(child["state"] != "Z" for child in found) and time.monotonic() < deadline:
            time.sleep(0.01)
            found = children()
        print(
            json.dumps(
                {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr, "children": found}
            )
        )
    finally:
        for child in children():
            with contextlib.suppress(ProcessLookupError):
                os.kill(child["pid"], signal.SIGKILL)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(child["pid"], 0)
        server.shutdown()
        server.server_close()
        serving.join()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
