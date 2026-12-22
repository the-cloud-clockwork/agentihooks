"""THROWAWAY: what the store costs one hook process on Redis and on NATS records. Ends red to print."""

import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.events.nats_server import cluster, free_port

ROOT = Path(__file__).resolve().parents[2]
HOOK = """
import json, time
a = time.perf_counter()
from scripts.swarm import hook_redis, store
b = time.perf_counter()
try:
    client = hook_redis.client()
    c = time.perf_counter()
    said = client.get("probe")
except Exception as error:
    c = time.perf_counter()
    said = f"{type(error).__name__}: {error}"
print(json.dumps([b - a, c - b, time.perf_counter() - c, str(said)[:120]]))
"""


def redis_server() -> str:
    if found := shutil.which("redis-server"):
        return found
    for command in (["update", "-qq"], ["install", "-y", "-qq", "--no-install-recommends", "redis-server"]):
        subprocess.run(["sudo", "-n", "apt-get", *command], capture_output=True, text=True)
    return shutil.which("redis-server") or pytest.fail("no redis-server on this runner")


def timed(name: str, environ: dict[str, str], times: int = 25) -> str:
    rows, walls = [], []
    for _ in range(times):
        begun = time.perf_counter()
        done = subprocess.run([sys.executable, "-c", HOOK], cwd=ROOT, env=environ, capture_output=True, text=True)
        walls.append(time.perf_counter() - begun)
        rows.append(json.loads(done.stdout) if done.stdout else [0, 0, 0, done.stderr[-300:]])
    imports, connect, read = (statistics.median(row[n] for row in rows) * 1000 for n in range(3))
    slowest = max(row[1] for row in rows) * 1000
    return (
        f"HOOK {name}: import {imports:.1f} ms, connect {connect:.1f} ms (slowest {slowest:.1f}), read {read:.2f} ms, "
        f"process {statistics.median(walls) * 1000:.0f} ms, answer {rows[-1][3]!r}"
    )


@pytest.mark.timeout(300)
def test_cost(tmp_path: Path) -> None:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    port = free_port()
    quiet = [redis_server(), "--port", str(port), "--save", "", "--appendonly", "no"]
    server = subprocess.Popen(quiet, stdout=subprocess.DEVNULL, cwd=tmp_path)
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH") if name in os.environ}
    plain = {**kept, "HOME": str(tmp_path), "AGENTIHOOKS_SWARM_REDIS_URL": f"redis://127.0.0.1:{port}/0"}
    told: list[str] = []
    try:
        time.sleep(1)
        with cluster(tmp_path / "nats") as urls, socket.create_server(("127.0.0.1", 0)) as silent:
            bus = open_bus(BusConfig(backend="nats", url=urls[0]))
            records = Answering(bus, BUCKET)
            records.provision(3)
            records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
            StoreClient(None, lambda: records).set("probe", "seen")
            on = {**plain, "AGENTIHOOKS_SWARM_STORE": "records", "AGENTIHOOKS_BUS": "nats"}
            told.append(timed("redis", plain))
            told.append(timed("records", {**on, "AGENTIHOOKS_BUS_URL": urls[0]}))
            told.append(
                timed("records, no server", {**on, "AGENTIHOOKS_BUS_URL": f"nats://127.0.0.1:{free_port()}"}, 8)
            )
            quiet_url = f"nats://127.0.0.1:{silent.getsockname()[1]}"
            told.append(timed("records, silent server", {**on, "AGENTIHOOKS_BUS_URL": quiet_url}, 8))
            told.append(timed("redis again", plain))
            bus.close()
    finally:
        server.terminate()
    pytest.fail("\n".join(told), pytrace=False)
