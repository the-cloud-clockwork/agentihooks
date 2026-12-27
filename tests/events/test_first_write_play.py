"""Throwaway play of issue 17173: whether the bus is refused the first write to a store it just created."""

import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nats.errors import NoRespondersError
from nats.js.api import StreamConfig
from nats.js.errors import NoStreamResponseError

from scripts.events import envelope, nats, nats_replicas
from scripts.events.bus import NoStream
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.nats_state import ScopedStateStore
from scripts.events.subjects import stream_name
from scripts.inbox.records import Records
from tests.events import nats_server

pytestmark = pytest.mark.unit
REFUSED = (NoStreamResponseError, NoStream, NoRespondersError)
PLAY_S = 20.0
GIVE_UP_S = 15.0
SAMPLES = 10
Opened = tuple[str, Callable[[], Any]]


def _control(bus: nats.NatsBus, name: str) -> Opened:
    async def made() -> BaseException | None:
        await nats_replicas.create(
            bus._js, bus._config.replicas, name, StreamConfig(subjects=[f"late.{name}.>"]), bus._config.replicas
        )
        try:
            await bus._js.publish(f"late.{name}.one", b"x")
        except NoStreamResponseError as error:
            return error
        return None

    first = [bus._loop.run(made())]

    def write() -> None:
        if error := first.pop() if first else None:
            raise error
        if not first:
            bus._loop.run(bus._js.publish(f"late.{name}.one", b"x"))

    return name, write


def _bucket(bus: nats.NatsBus, name: str) -> Opened:
    store = bus.state(name)
    return f"KV_{name}", lambda: store.create("first", b"x")


def _swarm_state(bus: nats.NatsBus, name: str) -> Opened:
    store = ScopedStateStore(bus, name, "inbox")
    return stream_name(name, "STATE_inbox"), lambda: store.create("first", b"x")


def _queue(bus: nats.NatsBus, name: str) -> Opened:
    queue = bus.queue(name, QueuePolicy())
    event = envelope.create(type="play", swarm="play", entity="task", key="first", version=0, author="play", data={})
    return nats.queue_stream(name), lambda: queue.offer(event)


def _records(bus: nats.NatsBus, name: str) -> Opened:
    records = Records(bus, name)
    records.provision(bus._config.replicas)
    return f"KV_{name}", lambda: records.run(lambda step: step.put("first", b"x"))


KINDS: dict[str, tuple[Callable[[nats.NatsBus, str], Opened], str]] = {
    "control": (_control, "late."),
    "bucket": (_bucket, "$KV."),
    "swarm-state": (_swarm_state, "swarm."),
    "queue": (_queue, "agentihooks.queue."),
    "records": (_records, "$KV."),
}


class _Seen:
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.samples: list[str] = []


def _one(bus: nats.NatsBus, kind: str, name: str, seen: _Seen) -> None:
    stream, write = KINDS[kind][0](bus, name)
    started, refusals, last = time.monotonic(), 0, ""
    while True:
        try:
            write()
            break
        except REFUSED as error:
            refusals, last = refusals + 1, type(error).__name__
            if time.monotonic() - started > GIVE_UP_S:
                seen.counts["never taken"] += 1
                break
            time.sleep(0.001)
    took = (time.monotonic() - started) * 1000
    info = bus._loop.run(bus._js.stream_info(stream))
    side = "connected" if info.cluster.leader == f"{nats_server.CLUSTER}-0" else "other"
    seen.counts[f"played, led by {side}"] += 1
    if refusals:
        seen.counts[f"refused, led by {side}"] += 1
        seen.samples.append(f"{stream} led by {side}: {last} {refusals} times, taken after {took:.1f} ms")
    bus._loop.run(bus._js.delete_stream(stream))


def _played(url: str, kind: str, replicas: int, side_by_side: int, most: int) -> str:
    bus = nats.open_bus(BusConfig(backend="nats", url=url, replicas=replicas))
    seen = _Seen()
    stop = time.monotonic() + PLAY_S

    def line(worker: int) -> None:
        for number in range(most):
            if time.monotonic() >= stop:
                return
            try:
                _one(bus, kind, f"play{worker}x{number}", seen)
            except Exception as error:
                seen.counts[f"other error {type(error).__name__}: {error}"[:120]] += 1

    try:
        workers = [threading.Thread(target=line, args=(worker,)) for worker in range(side_by_side)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(PLAY_S * 5)
        return "\n".join([f"PLAY {kind} {dict(sorted(seen.counts.items()))}", *seen.samples[:SAMPLES]])
    finally:
        bus.close()


@pytest.mark.timeout(240)
@pytest.mark.parametrize("side_by_side", [1, 8])
@pytest.mark.parametrize(("size", "replicas"), [(2, 1), (3, 3)], ids=["two-servers", "three-copies"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_natural(tmp_path: Path, kind: str, size: int, replicas: int, side_by_side: int) -> None:
    with nats_server.cluster(tmp_path / "cluster", size) as servers:
        shown = _played(servers[0], kind, replicas, side_by_side, 100_000)
    pytest.fail(shown)


@pytest.mark.timeout(240)
@pytest.mark.parametrize(("size", "replicas"), [(2, 1), (3, 3)], ids=["two-servers", "three-copies"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_held_back(tmp_path: Path, kind: str, size: int, replicas: int) -> None:
    with nats_server.cluster(tmp_path / "cluster", size, late=KINDS[kind][1]) as servers:
        shown = _played(servers[0], kind, replicas, 1, 12)
    pytest.fail(shown)
