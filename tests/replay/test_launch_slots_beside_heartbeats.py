"""THROWAWAY: how long a launch slot reservation takes on records while four hives send heartbeats. Ends red to print."""

import json
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from typing import Any

import pytest

from scripts.hive import registry
from scripts.routing import reservation
from scripts.routing.reservation import LaunchSlots
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import cluster

HIVES, AGENTS, SLOTS = 4, 60, [f"claude:s{number}" for number in range(6)]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with cluster(tmp_path_factory.mktemp("slots") / "nats") as urls:
        yield urls[0]


class Client:
    def __init__(self, url: str, name: str, provision: bool = False) -> None:
        from scripts.events.config import BusConfig
        from scripts.events.factory import open_bus
        from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
        from scripts.inbox.record_store import Answering

        self.bus = open_bus(BusConfig(backend="nats", url=url))
        self.records = Answering(self.bus, name)
        if provision:
            self.records.provision(3)
            self.records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        self.store = StoreClient(None, lambda: self.records)


def beat(
    url: str,
    name: str,
    hive: int,
    period_s: float,
    stop: threading.Event,
    beats: list[float],
) -> None:
    client = Client(url, name)
    slots, mine = (
        LaunchSlots(client.store),
        [f"e{n}" for n in range(AGENTS) if n % HIVES == hive],
    )
    stop.wait(period_s * hive / HIVES)
    while not stop.is_set():
        begun = time.monotonic()
        report: dict[str, Any] = {"_executions": {}}
        for n in (int(execution[1:]) for execution in mine):
            slot = SLOTS[n % len(SLOTS)]
            report[slot] = report.get(slot, 0) + 1
            report["_executions"].setdefault(slot, []).append(f"e{n}")
        client.store.set(f"{ROOT}:hive:h{hive}:sessions", json.dumps(report))
        slots.refresh(mine)
        beats.append(time.monotonic() - begun)
        stop.wait(max(period_s - (time.monotonic() - begun), 0))
    client.bus.close()


def slowed(records: Any, delay_s: float) -> None:
    """Every request of this client takes delay_s longer, as from a host that is further away."""
    for name in ("at_once", "commit"):
        plain: Callable[..., Any] = getattr(records, name)

        def late(*args: Any, plain: Callable[..., Any] = plain) -> Any:
            time.sleep(delay_s)
            return plain(*args)

        setattr(records, name, late)


@pytest.mark.timeout(170)
@pytest.mark.parametrize("delay_ms", [0, 10])
@pytest.mark.parametrize("period_s", [15.0, 1.0])
@pytest.mark.parametrize("before", [False, True])
def test_reservations_beside_heartbeats(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    before: bool,
    period_s: float,
    delay_ms: int,
) -> None:
    from scripts.inbox.record_store import Commands

    name = f"slots-{before}-{int(period_s)}-{delay_ms}".lower()
    tries: list[int] = []
    reported = reservation._Launch.reported

    def counted(launch: Any, commands: Any) -> Any:
        tries[-1] += 1
        return reported(launch, commands)

    def one_by_one(commands: Any, keys: list[str]) -> list[str | None]:
        return [commands.get(key) for key in keys]

    monkeypatch.setattr(reservation._Launch, "reported", counted)
    if before:
        monkeypatch.setattr(Commands, "glance", one_by_one)
    hives = [{"id": f"h{n}", "heartbeat_at": int(time.time() * 1000) + 600_000} for n in range(HIVES)]
    monkeypatch.setattr(registry, "hives", lambda client: hives)
    main = Client(url, name, provision=True)
    slots = LaunchSlots(main.store)
    for n in range(AGENTS):
        assert slots.acknowledge(f"e{n}", SLOTS[n % len(SLOTS)])
    stop, beats, took, failed = threading.Event(), list[float](), list[float](), 0
    with ExitStack() as stack:
        threads = [threading.Thread(target=beat, args=(url, name, n, period_s, stop, beats)) for n in range(HIVES)]
        for thread in threads:
            thread.start()
            stack.callback(thread.join)
        stack.callback(stop.set)
        time.sleep(period_s + 1)
        if delay_ms:
            slowed(main.records, delay_ms / 1000)
        end = time.monotonic() + 60
        while time.monotonic() < end and len(took) + failed < 60:
            tries.append(0)
            begun = time.monotonic()
            try:
                assert slots.reserve(SLOTS[len(tries) % len(SLOTS)], f"new{len(tries)}", 1000, 45_000)
                took.append(time.monotonic() - begun)
            except Exception as error:
                failed += 1
                print(type(error).__name__, error)
            slots.release(f"new{len(tries)}")
            time.sleep(0.25)
    main.bus.close()
    ordered = sorted(took) or [float("nan")]
    pytest.fail(
        f"SLOTS before={before} period={period_s}s delay={delay_ms}ms reservations={len(took)} failed={failed} "
        f"median={statistics.median(ordered) * 1000:.1f}ms p90={ordered[int(len(ordered) * 0.9)] * 1000:.1f}ms "
        f"slowest={ordered[-1] * 1000:.1f}ms tries_max={max(tries)} tries_mean={statistics.mean(tries):.2f} "
        f"beats={len(beats)} beat_median={statistics.median(beats or [0]) * 1000:.0f}ms",
        pytrace=False,
    )
