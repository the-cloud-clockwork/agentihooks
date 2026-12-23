"""Red on purpose: prints the per-second memory and disk proof for the production-size move. See memory_proof.py."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.events.nats_server import binary

FULL = {"archive": 88_823, "seated": 59_800, "transfers": 8_143, "items": 6_000, "tasks": 1_240}
ROOT = Path(__file__).resolve().parents[2]
WINDOW_S = int(os.environ.get("MEMORY_PROOF_WINDOW_S", "600"))


def redis_server() -> str:
    if found := shutil.which("redis-server"):
        return found
    for command in (["update", "-qq"], ["install", "-y", "-qq", "--no-install-recommends", "redis-server"]):
        done = subprocess.run(["sudo", "-n", "apt-get", *command], capture_output=True, text=True)
        print("apt", command[0], done.returncode, done.stderr[-800:])
    return shutil.which("redis-server") or pytest.fail("no redis-server on this runner")


def free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.timeout(WINDOW_S + 300)
def test_memory_proof(tmp_path: Path) -> None:
    binary()  # skips if nats-server is not on PATH
    root = tmp_path / "run"
    port, home = free_port(), root / "home"
    home.mkdir(parents=True)
    quiet = [redis_server(), "--port", str(port), "--save", "", "--appendonly", "no"]
    server = subprocess.Popen(quiet, stdout=subprocess.DEVNULL, cwd=root)
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "PYTHONPATH", "LD_LIBRARY_PATH") if name in os.environ}
    url = f"redis://127.0.0.1:{port}/0"
    environ = {**kept, "HOME": str(home), "AGENTIHOOKS_STATE_BACKEND": "redis", "PYTHONUNBUFFERED": "1"}
    environ["AGENTIHOOKS_SWARM_REDIS_URL"] = url
    out, err = root / "out", root / "err"
    try:
        time.sleep(1)
        with out.open("w") as told, err.open("w") as failed:
            command = [
                sys.executable,
                "-m",
                "tests.replay.memory_proof",
                url,
                str(root / "nats"),
                json.dumps(FULL),
                str(WINDOW_S),
            ]
            process = subprocess.Popen(command, cwd=ROOT, env=environ, stdout=told, stderr=failed)
            try:
                ended = f"exit {process.wait(WINDOW_S + 240)}"
            except subprocess.TimeoutExpired:
                process.kill()
                ended = f"killed after {WINDOW_S + 240} s"
    finally:
        server.terminate()
    text = out.read_text().splitlines()
    rows = [line for line in text if line.startswith("REPLAY ")]
    mem_rows = [line for line in text if line.startswith("REPLAYMEM")]
    thinned = mem_rows[::15]  # one sample every ~15s per server; the full per-second trace stays in the raw log
    pytest.fail(
        "\n".join(
            [
                f"window_s {WINDOW_S}",
                ended,
                *rows,
                f"{len(mem_rows)} per-second samples, thinned to {len(thinned)}:",
                *thinned,
                err.read_text()[-4000:],
            ]
        ),
        pytrace=False,
    )
