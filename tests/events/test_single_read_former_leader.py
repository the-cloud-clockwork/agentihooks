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

import nats as nats_py
import pytest
from nats.errors import Error as NatsError

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from scripts.inbox.records import Records, Write
from tests.events import nats_server

BUCKET, KEY = "single-read-proof", "hot"
STREAM, SUBJECT = f"KV_{BUCKET}", f"$KV.{BUCKET}.{KEY}"
SERVERS = 4
WRITE_EACH_S = 0.02
FREEZES_S = (1, 3, 5, 7, 9, 12)
ROUNDS, TARGETED, CONNECTIONS = 6, 8, 40
SETTLE_S = 60


async def _connected(url: str) -> list[Any]:
    """Streams of CONNECTIONS connections, as many as the processes of a live server hold, each its own."""
    return [(await nats_py.connect(url)).jetstream() for _ in range(CONNECTIONS)]


async def _disconnected(streams: list[Any]) -> None:
    await asyncio.gather(*(js._nc.close() for js in streams))


class Cluster:
    def __init__(self, servers: nats_server.Servers) -> None:
        self.pids = {f"{nats_server.CLUSTER}-{at}": servers._processes[url].pid for at, url in enumerate(servers)}
        self.buses: dict[str, Any] = {
            f"{nats_server.CLUSTER}-{at}": nats.open_bus(BusConfig(backend="nats", url=url, replicas=3))
            for at, url in enumerate(servers)
        }
        self.records = {name: Records(bus, BUCKET) for name, bus in self.buses.items()}
        self.streams = {
            f"{nats_server.CLUSTER}-{at}": self.buses[f"{nats_server.CLUSTER}-{at}"]._loop.run(_connected(url))
            for at, url in enumerate(servers)
        }

    def close(self) -> None:
        for name, bus in self.buses.items():
            bus._loop.run(_disconnected(self.streams[name]))
            bus.close()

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
    """Reads KEY over every connection, one read after another with each_s between them, while one writer replaces it.
    An answer is old when a later write was confirmed before the read began."""

    def __init__(self, cluster: Cluster, writer: str, each_s: float) -> None:
        self.cluster, self.writer, self.each_s = cluster, writer, each_s
        self.confirmed = 0
        self.rows = list[tuple[str, float, float, str, int]]()
        self.marks = (0, 0)
        self.done = threading.Event()

    async def _read(self, name: str, js: Any) -> None:
        confirmed, since = self.confirmed, time.monotonic()
        try:
            found = (await nats_batch.one_by_one(js, STREAM, [SUBJECT]))[0]
            said = "old" if found is None or found.seq < confirmed else "right"
        except (NatsError, asyncio.TimeoutError) as error:
            said = type(error).__name__
        self.rows.append((name, since, time.monotonic() - since, said, confirmed))

    async def _one_after_another(self, name: str, js: Any, first_s: float) -> None:
        await asyncio.sleep(first_s)
        while not self.done.is_set():
            await self._read(name, js)
            await asyncio.sleep(self.each_s)

    async def _reads(self, name: str) -> None:
        streams = self.cluster.streams[name]
        firsts = [self.each_s * at / len(streams) for at in range(len(streams))]
        await asyncio.gather(*(self._one_after_another(name, js, first) for js, first in zip(streams, firsts)))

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
        time.sleep(0.2)
        held = self.confirmed
        try:
            time.sleep(freeze_s - 0.2)
        finally:
            self.marks = (held, self.confirmed)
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
        found.close()


def _report(row: dict[str, Any]) -> None:
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        with (Path(folder) / f"single-read-{os.getpid()}.jsonl").open("a") as out:
            out.write(f"{json.dumps(row)}\n")


@pytest.mark.timeout(280)
@pytest.mark.parametrize("waited_s", (0.05, 1.0))
def test_a_single_read_that_waits_at_a_frozen_leader(cluster: Cluster, waited_s: float) -> None:
    """Asks the leader about the stream in the same moment, which shows whether the former leader answered at all."""
    names = list(cluster.pids)
    for number in range(TARGETED):
        old = cluster.leader(names[0])
        other = next(name for name in names if name != old)
        bus, records, before = cluster.buses[old], cluster.records[old], cluster.records[other].get(KEY).revision

        async def asked(bus: Any = bus, records: Records = records) -> list[Any]:
            info = bus._nc.request(f"$JS.API.STREAM.INFO.{STREAM}", b"", timeout=5)
            return await asyncio.gather(records._last_all([KEY]), info, return_exceptions=True)

        os.kill(cluster.pids[old], signal.SIGSTOP)
        try:
            new = cluster.leader(other, old)
            cluster.records[other].load({KEY: Write(b"y")})
            after = cluster.records[other].get(KEY).revision
            waiting = asyncio.run_coroutine_threadsafe(asked(), bus._loop._loop)
            time.sleep(waited_s)
        finally:
            os.kill(cluster.pids[old], signal.SIGCONT)
        read, info = waiting.result(30)
        said = type(read).__name__ if isinstance(read, BaseException) else read[0][0].seq
        about = {} if isinstance(info, BaseException) else json.loads(info.data)
        _report(
            {"waited_s": waited_s, "round": number, "old": old, "new": new, "before": before, "after": after}
            | {"read_got": said, "read_old": said == before}
            | {
                "info_from": (about.get("cluster") or {}).get("leader"),
                "info_seq": (about.get("state") or {}).get("last_seq"),
            }
        )


@pytest.mark.timeout(280)
@pytest.mark.parametrize("each_s", (0.1, 0.7))
@pytest.mark.parametrize("freeze_s", FREEZES_S, ids=lambda one: f"{one}s")
def test_how_many_single_reads_are_old_when_a_frozen_leader_wakes(
    cluster: Cluster, freeze_s: int, each_s: float
) -> None:
    names = list(cluster.pids)
    for number in range(ROUNDS):
        old = cluster.leader(names[0])
        writer = next(name for name in names if name != old)
        traffic = Traffic(cluster, writer, each_s)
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
                "confirmed_at_freeze_and_wake": traffic.marks,
                "asked_at_frozen_after_a_newer_write": sum(
                    row[0] == old and began < row[1] < woke and row[4] > traffic.marks[0] for row in traffic.rows
                ),
                "of_them": Counter(
                    row[3]
                    for row in traffic.rows
                    if row[0] == old and began < row[1] < woke and row[4] > traffic.marks[0]
                ),
                "old_elsewhere": sum(row[0] != old for row in stale),
                "each_s": each_s,
                "old": len(stale),
                "old_reads_as_seconds": round(len(stale) * each_s, 3),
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
