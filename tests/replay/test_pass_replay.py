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
MOST = {**FULL, "archive": 30_000}


def redis_server() -> str:
    if found := shutil.which("redis-server"):
        return found
    for command in (["update", "-qq"], ["install", "-y", "-qq", "--no-install-recommends", "redis-server"]):
        done = subprocess.run(["sudo", "-n", "apt-get", *command], capture_output=True, text=True)
        print("apt", command[0], done.returncode, done.stderr[-800:])
    return shutil.which("redis-server") or pytest.fail("no redis-server on this runner")


def replayed(root: Path, sizes: dict[str, int], limit_s: float) -> list[str]:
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
        with cluster(root / "nats") as urls, out.open("w") as told, err.open("w") as failed:
            command = [sys.executable, "-m", "tests.replay.pass_replay", url, urls[0], json.dumps(sizes)]
            process = subprocess.Popen(command, cwd=ROOT, env=environ, stdout=told, stderr=failed)
            try:
                ended = f"exit {process.wait(limit_s)}"
            except subprocess.TimeoutExpired:
                process.kill()
                ended = f"killed after {limit_s} s"
    finally:
        server.terminate()
    rows = [line for line in out.read_text().splitlines() if line.startswith("REPLAY")]
    return [f"sizes {sizes}", ended, *rows, err.read_text()[-2500:]]


@pytest.mark.timeout(660)
def test_replay(tmp_path: Path) -> None:
    told = replayed(tmp_path / "most", MOST, 330) + replayed(tmp_path / "full", FULL, 270)
    pytest.fail("\n".join(told), pytrace=False)


def test_the_type_errors_of_one_file() -> None:
    found = subprocess.run(
        ["basedpyright", "--outputjson", "tests/swarm/test_store_steps_nats.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    rows = json.loads(found.stdout)["generalDiagnostics"]
    told = [f"{row['range']['start']['line'] + 1} {row['severity']} {row.get('rule')} {row['message']}" for row in rows]
    pytest.fail("\n".join(told), pytrace=False)
