"""Measure per-second server memory and on-disk size through a real move of production-size data.

Runs three real, on-disk, clustered nats-server processes (3 replicas, 8 GiB file store each, matching the live
servers) and a real Redis, seeds the store at production size, runs the move (first copy, hold, second copy) exactly
as scripts.inbox.records_move does it in production, then keeps running ordinary ticks against the moved store for a
fixed real-time window. A background thread samples each nats-server process's RSS every second throughout. Each
nats-server is started under an address-space cap matching the production container's 4 GiB memory limit, so a
process that would have been OOM-killed in production fails visibly here too.
"""

import json
import os
import resource
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

REDIS, ROOT, SIZES, WINDOW_S = sys.argv[1], Path(sys.argv[2]), json.loads(sys.argv[3]), float(sys.argv[4])
SLUG = "sw"
MEM_CAP_BYTES = 4 << 30
FILE_STORE_BYTES = 8 << 30
CLUSTER_NAME = "memproof"
SAMPLE_S = 1.0
SETTLE_S = 45.0


def say(kind, **row):
    print("REPLAY", json.dumps({"kind": kind, **row}), flush=True)


def _rss_kb(pid: int) -> int | None:
    try:
        text = Path(f"/proc/{pid}/status").read_text()
    except FileNotFoundError:
        return None
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return None


class Sampler:
    """Samples VmRSS of each given pid once a second until stopped."""

    def __init__(self, pids: list[int]) -> None:
        self.pids, self.rows, self.stop = pids, [], threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        begun = time.monotonic()
        while not self.stop.is_set():
            at = round(time.monotonic() - begun, 1)
            for index, pid in enumerate(self.pids):
                kb = _rss_kb(pid)
                if kb is not None:
                    self.rows.append((at, index, kb))
            self.stop.wait(SAMPLE_S)

    def start(self) -> None:
        self.thread.start()

    def finish(self) -> list[tuple[float, int, int]]:
        self.stop.set()
        self.thread.join(5)
        return self.rows


def _held_port() -> socket.socket:
    hold = socket.socket()
    hold.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    hold.bind(("127.0.0.1", 0))
    return hold


def _capped() -> None:
    """preexec_fn: cap this process's address space at MEM_CAP_BYTES, the production container's memory limit."""
    resource.setrlimit(resource.RLIMIT_AS, (MEM_CAP_BYTES, MEM_CAP_BYTES))


def _wait_url(ports: Path, name: str, pid: int, deadline_s: float = 20) -> str:
    stop = time.monotonic() + deadline_s
    path = ports / f"{name}_{pid}.ports"
    while time.monotonic() < stop:
        try:
            return json.loads(path.read_text())["nats"][0]
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.05)
    raise RuntimeError(f"nats-server {pid} did not publish its listener")


def nats_cluster(root: Path, size: int = 3):
    """Like tests.events.nats_server.cluster, but on real disk with production-size file and memory caps."""
    executable = shutil.which("nats-server") or sys.exit("nats-server is not on PATH")
    name = Path(executable).name
    ports = root / "ports"
    ports.mkdir(parents=True, exist_ok=True)
    holds = [_held_port() for _ in range(size)]
    listens = [f"127.0.0.1:{hold.getsockname()[1]}" for hold in holds]
    routes = [f"nats://{listen}" for listen in listens]
    processes: list[subprocess.Popen] = []
    for index, listen in enumerate(listens):
        store = root / f"store-{index}"
        store.mkdir(parents=True, exist_ok=True)
        config = root / f"server-{index}.conf"
        config.write_text(
            json.dumps(
                {
                    "server_name": f"{CLUSTER_NAME}-{index}",
                    "listen": "127.0.0.1:-1",
                    "ports_file_dir": str(ports),
                    "jetstream": {"store_dir": str(store), "max_file_store": FILE_STORE_BYTES},
                    "cluster": {"name": CLUSTER_NAME, "listen": listen, "routes": routes},
                }
            )
        )
        with (root / f"server-{index}.log").open("w") as out:
            processes.append(
                subprocess.Popen([executable, "-c", str(config)], stdout=out, stderr=out, preexec_fn=_capped)
            )
    for hold in holds:
        hold.close()
    urls = [_wait_url(ports, name, process.pid) for process in processes]
    from tests.events.nats_server import _replicated

    _replicated(urls[0], size)
    return urls, processes


def _fill(pipe, prefix: str, count: int, value_bytes: int, flush_every: int = 2000) -> None:
    value = "v" * value_bytes
    for number in range(count):
        pipe.set(f"{prefix}{number:08x}", value)
        if number % flush_every == flush_every - 1:
            pipe.execute()
    pipe.execute()


def _fill_hash(pipe, key: str, count: int, value_bytes: int, flush_every: int = 2000) -> None:
    value = "a" * value_bytes
    for number in range(count):
        pipe.hset(key, f"{number:032x}", value)
        if number % flush_every == flush_every - 1:
            pipe.execute()
    pipe.execute()


def seed(store):
    from scripts.swarm import fencing
    from scripts.swarm.store import AgentRecord, SwarmConfig

    begun = time.monotonic()
    store.create(SwarmConfig(SLUG, ".", 2, 0, state="running"))
    agents = []
    for number in (1, 2):
        agent = AgentRecord(
            store.next_name(SLUG, "eng"), "eng", f"t{number}", seat=f"eng-{number}@{SLUG}", state="working"
        )
        agents.append(store.start_execution(SLUG, agent))
        store.seats.occupy(agent.seat, agent.name, 1)
        store.claim(SLUG, agent.task, agent.name, 86_400_000)
    fencing.migrate_records(store, SLUG, writers_upgraded=True)
    fence = next(key for key in store.redis.scan_iter(match="*:fence:executions"))
    pipe = store.redis.pipeline(transaction=False)
    _fill_hash(pipe, fence.replace(":executions", ":archive"), 88_947, 1202)
    _fill_hash(pipe, fence.replace(":executions", ":archived-names"), 52_151, 121)
    for prefix, count, value_bytes in (
        ("agentihooks:seat-of:synthetic-", SIZES["seat_of"], 145),
        ("agentihooks:inbox:open-size:synthetic-", SIZES["open_size"], 94),
        ("agentihooks:names:name:synthetic-", SIZES["names"], 247),
        ("agentihooks:inbox:item:synthetic-", SIZES["items_hist"] // 2, 985),
        ("agentihooks:inbox:history:synthetic-", SIZES["items_hist"] - SIZES["items_hist"] // 2, 985),
        ("agentihooks:swarm:rig-grade-swarm:progress:synthetic-", SIZES["progress"], 1500),
        ("agentihooks:swarm:rig-grade-swarm:wait-history:synthetic-", SIZES["wait_history"], 2500),
        ("agentihooks:hive:root:workspace:synthetic-", SIZES["workspaces"], 60976),
        ("agentihooks:seat:synthetic-", SIZES["seat"], 94846),
        ("agentihooks:hive:root:launch-orders:synthetic-", SIZES["launch_orders"], 13080),
        ("agentihooks:swarm:state:misc:synthetic-", SIZES["misc"], 703),
    ):
        _fill(pipe, prefix, count, value_bytes)
    say(
        "seeded", seconds=round(time.monotonic() - begun, 1), keys=store.redis.dbsize(), agents=[a.name for a in agents]
    )
    return agents


def offline(stack):
    from hooks.classifier import ClassifierUnavailable
    from scripts.hive import write_stop
    from scripts.swarm import difficulty, github_reads

    stack.enter_context(patch.object(write_stop, "unknown", lambda redis: []))
    for name in ("rest", "snapshot", "conditional_pages", "job_log", "run"):
        stack.enter_context(patch.object(github_reads, name, side_effect=FileNotFoundError("GitHub is offline")))
    stack.enter_context(patch.object(difficulty, "decide", Mock(side_effect=ClassifierUnavailable("offline"))))


def tick_for(side, store, agents, window_s):
    from scripts.swarm import cli
    from tests.inbox.test_wake import FakeHerdr
    from tests.swarm.test_tick import FakeLedger, FakeRuntime

    task_count = 1240
    tasks = [{"id": a.task, "state": "claimed", "claimed_by": a.name, "title": a.task} for a in agents]
    tasks += [{"id": f"t{number}", "state": "done", "done": True} for number in range(3, task_count // 2)]
    tasks += [
        {"id": f"t{number}", "state": "open", "depends_on": ["t1"]} for number in range(task_count // 2, task_count)
    ]
    ledger, runtime = FakeLedger(tasks), FakeRuntime()
    runtime.live = {a.name for a in agents}
    deadline, number, failed = time.monotonic() + window_s, 0, 0
    begun = time.monotonic()
    while time.monotonic() < deadline:
        try:
            cli.run_tick(store, SLUG, ledger, runtime, FakeHerdr({}), scheduled=True)
        except Exception as error:
            failed += 1
            if failed <= 3:
                say("tick failed", side=side, number=number, error=repr(error)[:200])
        number += 1
    say("ticked", side=side, passes=number, failed=failed, seconds=round(time.monotonic() - begun, 1))


def disk_bytes(path: Path) -> int:
    return sum(file.stat().st_size for file in path.rglob("*") if file.is_file())


def main():
    import redis

    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox import records_move
    from scripts.inbox.record_client import ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering
    from scripts.swarm.store import RedisStore

    plain = redis.Redis.from_url(REDIS, decode_responses=True)
    agents = seed(RedisStore(plain))

    urls, processes = nats_cluster(ROOT / "nats")
    sampler = Sampler([process.pid for process in processes])
    sampler.start()
    try:
        with ExitStack() as stack:
            offline(stack)
            bus = open_bus(BusConfig(backend="nats", url=urls[0]))
            records = Answering(bus, "memproof")
            records.provision(3)
            begun = time.monotonic()
            moved = records_move.move(plain, records, ON_RECORDS, settle_s=SETTLE_S)
            say("moved", seconds=round(time.monotonic() - begun, 1), **moved)
            say("records", total=len(records.names()) + len(records.logins.names()))
            client = StoreClient(plain, lambda: records)
            assert client.on_records()
            tick_for("records", RedisStore(client), agents, WINDOW_S)
            say("done", keys_in_redis=plain.dbsize())
            bus.close()
    finally:
        rows = sampler.finish()
        peaks = {}
        for _, index, kb in rows:
            peaks[index] = max(peaks.get(index, 0), kb)
        exits = []
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                exits.append(process.wait(10))
            except subprocess.TimeoutExpired:
                process.kill()
                exits.append(process.wait(10))
        disk = {index: disk_bytes(ROOT / "nats" / f"store-{index}") for index in range(len(processes))}
        say(
            "memory",
            cap_bytes=MEM_CAP_BYTES,
            peak_rss_kb=peaks,
            exit_codes=exits,
            cap_hit=[code not in (0, -15, None) for code in exits],
            samples=len(rows),
        )
        say("disk", file_store_cap_bytes=FILE_STORE_BYTES, used_bytes=disk)
        for at, index, kb in rows:
            print("REPLAYMEM", json.dumps({"t": at, "server": index, "rss_kb": kb}), flush=True)


if __name__ == "__main__":
    print("home", os.environ.get("HOME"), flush=True)
    main()
