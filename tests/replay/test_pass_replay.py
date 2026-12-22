import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.events.nats_server import cluster, free_port

ROOT = Path(__file__).resolve().parents[2]
FULL = {"archive": 88_823, "seated": 59_800, "transfers": 8_143, "items": 6_000, "tasks": 1_240}
SMALL = {"archive": 500, "seated": 500, "transfers": 100, "items": 100, "tasks": 60}


def redis_server() -> str:
    if found := shutil.which("redis-server"):
        return found
    for command in (["update", "-qq"], ["install", "-y", "-qq", "--no-install-recommends", "redis-server"]):
        done = subprocess.run(["sudo", "-n", "apt-get", *command], capture_output=True, text=True)
        print("apt", command[0], done.returncode, done.stderr[-800:])
    return shutil.which("redis-server") or pytest.fail("no redis-server on this runner")


@pytest.mark.timeout(660)
@pytest.mark.parametrize("sizes", [SMALL, FULL], ids=["small", "full"])
def test_replay(tmp_path: Path, sizes: dict[str, int]) -> None:
    port, home = free_port(), tmp_path / "home"
    home.mkdir()
    server = subprocess.Popen(
        [redis_server(), "--port", str(port), "--save", "", "--appendonly", "no"],
        stdout=subprocess.DEVNULL,
        cwd=tmp_path,
    )
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "PYTHONPATH", "LD_LIBRARY_PATH") if name in os.environ}
    environ = {**kept, "HOME": str(home), "AGENTIHOOKS_STATE_BACKEND": "redis", "PYTHONUNBUFFERED": "1"}
    environ["AGENTIHOOKS_SWARM_REDIS_URL"] = f"redis://127.0.0.1:{port}/0"
    try:
        time.sleep(1)
        with cluster(tmp_path / "nats") as urls:
            command = [
                sys.executable,
                "-m",
                "tests.replay.pass_replay",
                environ["AGENTIHOOKS_SWARM_REDIS_URL"],
                urls[0],
            ]
            found = subprocess.run(
                [*command, json.dumps(sizes)], cwd=ROOT, env=environ, capture_output=True, text=True, timeout=600
            )
    finally:
        server.terminate()
    rows = [line for line in found.stdout.splitlines() if line.startswith("REPLAY")]
    print("\n".join(rows), found.stderr[-6000:], sep="\n")
    pytest.fail("\n".join([f"exit {found.returncode}", *rows, found.stderr[-6000:]]), pytrace=False)
