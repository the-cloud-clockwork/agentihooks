"""Reads one record while the leader of its bucket is frozen, wakes and still says that it leads."""

import asyncio
import json
import os
import signal
import statistics
import threading
import time
from collections import Counter
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from nats.errors import Error as NatsError

from scripts.events import nats
from scripts.events.config import BusConfig
from scripts.inbox.records import Records, Write
from tests.events import nats_server

BUCKET, KEY = "single-read-proof", "hot"
STREAM, SUBJECT = f"KV_{BUCKET}", f"$KV.{BUCKET}.{KEY}"
SERVERS = 4
READ_EACH_S, WRITE_EACH_S = 0.005, 0.02
FREEZES_S = (1, 3, 5, 7, 9, 12)
ROUNDS = 3
SETTLE_S = 60


class Cluster:
    def __init__(self, servers: nats_server.Servers) -> None:
        self.pids = {f"{nats_server.CLUSTER}-{at}": servers._processes[url].pid for at, url in enumerate(servers)}
        self.buses: dict[str, Any] = {
            f"{nats_server.CLUSTER}-{at}": nats.open_bus(BusConfig(backend="nats", url=url, replicas=3))
            for at, url in enumerate(servers)
        }
        self.records = {name: Records(bus, BUCKET) for name, bus in self.buses.items()}

    def leader(self, through: str, not_led_by: str = "") -> str:
        """The leader once it names itself and, unless one server is frozen, each other server holds what it does."""
        bus, stop = self.buses[through], time.monotonic() + SETTLE_S
        while time.monotonic() < stop:
            with suppress(NatsError, asyncio.TimeoutError):
                cluster = bus._loop.run(bus._js.stream_info(STREAM)).cluster
                others = cluster.replicas or []
                if cluster.leader not in (None, "", not_led_by) and (
                    not_led_by or (len(others) == 2 and all(one.current for one in others))
                ):
                    return cluster.leader
            time.sleep(0.05)
        raise AssertionError(f"{STREAM} did not settle in {SETTLE_S}s")


class Traffic:
    """Reads KEY on each server at a fixed pace, whether earlier reads were answered or not, while one writer replaces
    it. An answer is old when a later write was confirmed before the read began."""

    def __init__(self, cluster: Cluster, writer: str) -> None:
        self.cluster, self.writer = cluster, writer
        self.confirmed = 0
        self.rows = list[tuple[str, float, float, str]]()
        self.done = threading.Event()

    async def _read(self, name: str) -> None:
        confirmed, since = self.confirmed, time.monotonic()
        try:
            found = (await self.cluster.records[name]._last_all([KEY]))[0][0]
            said = "old" if found is None or found.seq < confirmed else "right"
        except (NatsError, asyncio.TimeoutError) as error:
            said = type(error).__name__
        self.rows.append((name, since, time.monotonic() - since, said))

    async def _reads(self, name: str) -> None:
        reads, due = set[asyncio.Task[None]](), time.monotonic()
        while not self.done.is_set():
            reads.add(asyncio.create_task(self._read(name)))
            due += READ_EACH_S
            await asyncio.sleep(max(0.0, due - time.monotonic()))
        await asyncio.gather(*reads)

    async def _writes(self) -> None:
        js = self.cluster.buses[self.writer]._js
        while not self.done.is_set():
            with suppress(NatsError, asyncio.TimeoutError):
                self.confirmed = max(self.confirmed, (await js.publish(SUBJECT, b"x", timeout=1)).seq)
            await asyncio.sleep(WRITE_EACH_S)

    def run(self, frozen: str, freeze_s: float) -> tuple[float, float]:
        calls = [(name, self._reads(name)) for name in self.cluster.buses] + [(self.writer, self._writes())]
        running = [asyncio.run_coroutine_threadsafe(call, self.cluster.buses[name]._loop._loop) for name, call in calls]
        time.sleep(1)
        os.kill(self.cluster.pids[frozen], signal.SIGSTOP)
        began = time.monotonic()
        try:
            time.sleep(freeze_s)
        finally:
            os.kill(self.cluster.pids[frozen], signal.SIGCONT)
        woke = time.monotonic()
        time.sleep(6)
        self.done.set()
        for one in running:
            one.result(60)
        return began, woke


@pytest.fixture
def cluster(tmp_path: Path) -> Any:
    with nats_server.cluster(tmp_path / "cluster", SERVERS) as servers:
        found = Cluster(servers)
        next(iter(found.records.values())).provision(replicas=3)
        next(iter(found.records.values())).load({KEY: Write(b"x"), "other": Write(b"x")})
        yield found
        for bus in found.buses.values():
            bus.close()


def _report(row: dict[str, Any]) -> None:
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        with (Path(folder) / f"single-read-{os.getpid()}.jsonl").open("a") as out:
            out.write(f"{json.dumps(row)}\n")


@pytest.mark.timeout(280)
@pytest.mark.parametrize("freeze_s", FREEZES_S, ids=lambda one: f"{one}s")
def test_how_many_single_reads_are_old_when_a_frozen_leader_wakes(cluster: Cluster, freeze_s: int) -> None:
    names = list(cluster.pids)
    for number in range(ROUNDS):
        old = cluster.leader(names[0])
        writer = next(name for name in names if name != old)
        traffic = Traffic(cluster, writer)
        began, woke = traffic.run(old, freeze_s)
        stale = [row for row in traffic.rows if row[3] == "old"]
        _report(
            {
                "freeze_s": freeze_s,
                "round": number,
                "leader": old,
                "later": cluster.leader(writer),
                "said": Counter(row[3] for row in traffic.rows),
                "said_at_frozen": Counter(row[3] for row in traffic.rows if row[0] == old),
                "old_elsewhere": sum(row[0] != old for row in stale),
                "old_reads_as_seconds": round(len(stale) * READ_EACH_S, 3),
                "old_asked_after_wake": sum(row[1] >= woke for row in stale),
                "old_last_asked_after_wake_s": round(max((row[1] - woke for row in stale), default=0), 3),
                "old_answered_in_under_1s": sum(row[2] < 1 for row in stale),
                "old_quickest_s": round(min((row[2] for row in stale), default=0), 4),
                "frozen_for_s": round(woke - began, 2),
            }
        )


@pytest.mark.timeout(300)
def test_how_long_a_single_read_takes_beside_a_checked_one(cluster: Cluster) -> None:
    names = list(cluster.pids)
    leader = cluster.leader(names[0])
    for name in names:
        records, took = cluster.records[name], dict[str, list[float]](one=[], checked=[])
        for _ in range(1500):
            for way, keys in (("one", [KEY]), ("checked", [KEY, "other"])):
                since = time.perf_counter()
                records.many(keys)
                took[way].append(time.perf_counter() - since)
        cuts = {way: statistics.quantiles(some, n=100) for way, some in took.items()}
        _report(
            {"through": name, "leads": name == leader}
            | {way: {"p50_ms": round(cut[49] * 1e3, 3), "p99_ms": round(cut[98] * 1e3, 3)} for way, cut in cuts.items()}
        )
