"""Throwaway play of issue 17173: whether the bus is refused the first write to a store it just created."""

import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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


def _one(bus: nats.NatsBus, kind: str, name: str, seen: _Seen, here: str) -> None:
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
    side = "connected" if info.cluster.leader == here else "other"
    seen.counts[f"played, led by {side}"] += 1
    if refusals:
        seen.counts[f"refused, led by {side}"] += 1
        seen.samples.append(f"{stream} led by {side}: {last} {refusals} times, taken after {took:.1f} ms")
    bus._loop.run(bus._js.delete_stream(stream))


def _played(url: str, kind: str, replicas: int, side_by_side: int, most: int, here: str) -> str:
    bus = nats.open_bus(BusConfig(backend="nats", url=url, replicas=replicas))
    seen = _Seen()
    stop = time.monotonic() + PLAY_S

    def line(worker: int) -> None:
        for number in range(most):
            if time.monotonic() >= stop:
                return
            try:
                _one(bus, kind, f"play{worker}x{number}", seen, here)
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


NOISE = """
import asyncio, sys, nats

async def main() -> None:
    near, far = await nats.connect(sys.argv[1]), await nats.connect(sys.argv[2])
    taken = 0

    async def take(msg):
        nonlocal taken
        taken += 1

    await near.subscribe("noise", cb=take, pending_msgs_limit=-1, pending_bytes_limit=-1)
    await near.flush()
    print("on", flush=True)
    sent = 0
    while True:
        for _ in range(16):
            await far.publish("noise", b"x" * 500_000)
            sent += 1
        await far.flush(30)
        while sent - taken > 256:
            await asyncio.sleep(0.001)

asyncio.run(main())
"""


@contextmanager
def _noise(near: str, far: str) -> Iterator[None]:
    """Large messages of the same account from the server that leads the stores to the one the bus is connected to."""
    process = subprocess.Popen([sys.executable, "-c", NOISE, near, far], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout and process.stdout.readline().strip() == "on"
        yield
        assert process.poll() is None, "the noise ended"
    finally:
        process.kill()
        process.wait(10)


def _leading(url: str) -> int:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        bus.state("asked")
        info = bus._loop.run(bus._js.stream_info("KV_asked"))
        return int(info.cluster.leader.rpartition("-")[2])
    finally:
        bus.close()


@pytest.mark.timeout(240)
@pytest.mark.parametrize("side_by_side", [1, 8])
@pytest.mark.parametrize("noisy", [False, True], ids=["quiet", "noisy"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_led_by_the_other(tmp_path: Path, kind: str, noisy: bool, side_by_side: int) -> None:
    with nats_server.cluster(tmp_path / "cluster", 2) as servers:
        far = _leading(servers[0])
        near = 1 - far
        here = f"{nats_server.CLUSTER}-{near}"
        if noisy:
            with _noise(servers[near], servers[far]):
                shown = _played(servers[near], kind, 1, side_by_side, 100_000, here)
        else:
            shown = _played(servers[near], kind, 1, side_by_side, 100_000, here)
    pytest.fail(shown)
