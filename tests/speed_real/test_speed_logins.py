"""Throwaway measurement: what a login without the direct get pays, and what threads of one connection wait for."""

import collections
import json
import statistics
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.store import InboxStore
from scripts.routing.reservation import LaunchSlots
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import cluster

NAMES, FEW, ROWS = 60_000, 175, 9_000
BIG = f"{ROOT}:swarm:sw:seats"
names = [f"{ROOT}:seat-of:agent-name-{number}" for number in range(NAMES)]
notes: list[str] = []


def note(line: str) -> None:
    notes.append(line)
    Path("speed.txt").write_text("\n".join(notes) + "\n")


def login(url: str, direct: bool) -> tuple[Any, StoreClient]:
    bus = open_bus(BusConfig(backend="nats", url=url, provision=False))
    records = Answering(bus, "swarm-records", "swarm-login-records")
    for held in (records, records.logins):
        held._direct = direct
    return bus, StoreClient(None, lambda: records)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with cluster(tmp_path_factory.mktemp("speed")) as urls:
        bus = open_bus(BusConfig(backend="nats", url=urls[0]))
        records = Answering(bus, "swarm-records", "swarm-login-records")
        records.provision(replicas=3)
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        client, begun = StoreClient(None, lambda: records), time.perf_counter()
        for start in range(0, NAMES, 900):
            with client.pipeline(transaction=False) as pipe:
                for name in names[start : start + 900]:
                    pipe.set(name, "eng-1@sw")
                pipe.execute()
        for number in range(FEW):
            client.set(f"{ROOT}:few:{number}", "x")
        client.hset(BIG, mapping={f"f{number}": "x" * 900 for number in range(ROWS)})
        note(f"filled {NAMES} names in {time.perf_counter() - begun:.0f} s")
        yield urls[0]
        bus.close()


def spread(took: list[float]) -> str:
    return f"middle {statistics.median(took):9.1f} ms, slowest {max(took):9.1f} ms, {len(took)} times" if took else "-"


def timed(act: Callable[[], Any], times: int, wrong: collections.Counter[str]) -> list[float]:
    took: list[float] = []
    for _ in range(times):
        begun = time.perf_counter()
        try:
            act()
        except Exception as error:
            wrong[f"{type(error).__name__}: {error} after {time.perf_counter() - begun:.0f} s"[:120]] += 1
        else:
            took.append((time.perf_counter() - begun) * 1000)
    return took


def told(label: str, took: list[float], wrong: collections.Counter[str]) -> None:
    note(f"{label:64} {spread(took)}{f', failed {dict(wrong)}' if wrong else ''}")


LOGINS = [pytest.param(True, id="direct"), pytest.param(False, id="hive")]


@pytest.mark.timeout(400)
@pytest.mark.parametrize("direct", LOGINS)
def test_reads_of_many_keys(url: str, direct: bool) -> None:
    bus, client = login(url, direct)
    for size, times in ((1, 30), (10, 30), (100, 15), (500, 8), (5_000, 3), (NAMES, 2)):
        wrong = collections.Counter[str]()
        took = timed(lambda size=size: client.mget(names[:size]), times, wrong)
        told(f"{'direct' if direct else 'hive  '} read {size} keys", took, wrong)
    bus.close()


@pytest.mark.timeout(400)
@pytest.mark.parametrize("direct", LOGINS)
def test_a_reservation_among_rows_that_heartbeats_keep_writing(url: str, direct: bool) -> None:
    beats, beating = login(url, True)
    bus, client = login(url, direct)
    slots = LaunchSlots(client)
    for listed in (50, 200, 500):
        rows = [f"exe-{listed}-{number}" for number in range(listed)]
        beating.delete(f"{ROOT}:launch-slots")
        beating.sadd(f"{ROOT}:launch-slots", *rows)
        with beating.pipeline(transaction=False) as pipe:
            for row in rows:
                pipe.set(f"{ROOT}:launch-slot:{row}", json.dumps({"slot": "s", "state": "live"}), px=300_000)
            pipe.execute()
        for every_s in (0, 15):
            stop, written = threading.Event(), [0]

            def beat(rows: list[str] = rows, stop: threading.Event = stop, written: list[int] = written) -> None:
                begun = time.monotonic()
                while not stop.is_set():
                    beating.pexpire(f"{ROOT}:launch-slot:{rows[written[0] % len(rows)]}", 300_000)
                    written[0] += 1
                    stop.wait(max(0.0, begun + written[0] * 15 / len(rows) - time.monotonic()))

            writer = threading.Thread(target=beat)
            if every_s:
                writer.start()
            wrong, begun = collections.Counter[str](), time.monotonic()
            held = iter(range(10**6))
            fresh = f"new-{direct}-{listed}-{every_s}"
            took = timed(lambda: slots.reserve("s", f"{fresh}-{next(held)}", 10**6, 300_000), 30, wrong)
            rate = written[0] / (time.monotonic() - begun)
            stop.set()
            if every_s:
                writer.join()
            label = f"{'direct' if direct else 'hive  '} reserve among {listed} launches, {rate:.0f} beats a second"
            told(label, took, wrong)
    beats.close()
    bus.close()


@pytest.mark.timeout(300)
@pytest.mark.parametrize("direct", LOGINS)
def test_threads_of_one_connection(url: str, direct: bool) -> None:
    bus, client = login(url, direct)
    kind = "direct" if direct else "hive  "
    store, sent = InboxStore(client, session_id="s1"), iter(range(10**6))
    acts: dict[str, tuple[Callable[[], Any], int]] = {
        f"a value of {ROWS} rows, 8 MB": (lambda: client.hgetall(BIG), 4),
        f"list {FEW} keys": (lambda: client.keys(f"{ROOT}:few:*"), 15),
        "read 10 keys": (lambda: client.mget(names[:10]), 40),
        "send one message": (lambda: store.send("swarm", f"{kind.strip()}-{next(sent)}", "x" * 600), 25),
    }
    for label, (act, times) in acts.items():
        for threads in (1, 4, 12):
            wrong, begun = collections.Counter[str](), time.perf_counter()
            with ThreadPoolExecutor(threads) as pool:
                running = [pool.submit(timed, act, times, wrong) for _ in range(threads)]
                took = [one for found in running for one in found.result()]
            rate = len(took) / (time.perf_counter() - begun)
            told(f"{kind} {label}, {threads} threads, {rate:.0f} a second", took, wrong)
    bus.close()


@pytest.mark.timeout(200)
@pytest.mark.parametrize("direct", LOGINS)
def test_small_reads_while_a_large_listing_runs(url: str, direct: bool) -> None:
    bus, client = login(url, direct)
    kind, stop = "direct" if direct else "hive  ", threading.Event()
    wrong_large, large = collections.Counter[str](), list[float]()

    def listing() -> None:
        while not stop.is_set():
            large.extend(timed(lambda: client.keys(f"{ROOT}:seat-of:*"), 1, wrong_large))

    running = threading.Thread(target=listing)
    running.start()
    try:
        for label, act in (
            (f"list {FEW} keys", lambda: client.keys(f"{ROOT}:few:*")),
            ("read 10 keys", lambda: client.mget(names[:10])),
        ):
            wrong = collections.Counter[str]()
            with ThreadPoolExecutor(4) as pool:
                asked = [pool.submit(timed, act, 6, wrong) for _ in range(4)]
                took = [one for found in asked for one in found.result()]
            told(f"{kind} {label}, 4 threads beside a listing of {NAMES}", took, wrong)
    finally:
        stop.set()
        running.join()
    told(f"{kind} the listing of {NAMES} beside them", large, wrong_large)
    bus.close()
    warnings.warn("done", stacklevel=1)
