"""Throwaway play: whether a second process that opens a store another one created a moment before is refused its first
write. It ends red on purpose, the counts are in the failure text."""

import multiprocessing
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest
from nats.errors import NoRespondersError
from nats.js import JetStreamContext
from nats.js.errors import NoStreamResponseError, NotFoundError

from scripts.events import envelope, nats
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
SAMPLES = 6
Opened = tuple[str, Callable[[], Any]]


def _bucket(bus: nats.NatsBus, name: str, who: str) -> Opened:
    store = bus.state(name)
    return f"KV_{name}", lambda: store.create(who, b"x")


def _swarm_state(bus: nats.NatsBus, name: str, who: str) -> Opened:
    store = ScopedStateStore(bus, name, "inbox")
    return stream_name(name, "STATE_inbox"), lambda: store.create(who, b"x")


def _queue(bus: nats.NatsBus, name: str, who: str) -> Opened:
    queue = bus.queue(name, QueuePolicy())
    event = envelope.create(type="play", swarm="play", entity="task", key=who, version=0, author=who, data={})
    return nats.queue_stream(name), lambda: queue.offer(event)


def _records(bus: nats.NatsBus, name: str, who: str) -> Opened:
    records = Records(bus, name)
    if bus._config.provision:
        records.provision(bus._config.replicas)
    else:
        bus._loop.run(bus._js.stream_info(f"KV_{name}"))
    return f"KV_{name}", lambda: records.run(lambda step: step.put(who, b"x"))


KINDS: dict[str, tuple[Callable[[nats.NatsBus, str, str], Opened], str]] = {
    "bucket": (_bucket, "$KV."),
    "swarm-state": (_swarm_state, "swarm."),
    "queue": (_queue, "agentihooks.queue."),
    "records": (_records, "$KV."),
}


def _opener(pipe: Connection, url: str, replicas: int, kind: str, who: str, provision: bool) -> None:
    """One process of its own: opens each store it is told of, writes at once, and says how that went."""
    made: list[bool | None] = []
    add_stream = JetStreamContext.add_stream

    async def noted(self: JetStreamContext, *args: Any, **kwargs: Any) -> Any:
        info = await add_stream(self, *args, **kwargs)
        made.append(info.did_create)
        return info

    JetStreamContext.add_stream = noted
    bus = nats.open_bus(BusConfig(backend="nats", url=url, replicas=replicas, provision=provision))
    pipe.send("ready")
    try:
        while name := pipe.recv():
            made.clear()
            started = time.monotonic()
            while True:
                try:
                    stream, write = KINDS[kind][0](bus, name, who)
                    break
                except NotFoundError:
                    if time.monotonic() - started > GIVE_UP_S:
                        raise
            opened, refusals, last = time.monotonic(), 0, ""
            while True:
                try:
                    write()
                    break
                except REFUSED as error:
                    refusals, last = refusals + 1, type(error).__name__
                    if time.monotonic() - opened > GIVE_UP_S:
                        last += " never taken"
                        break
                    time.sleep(0.001)
            pipe.send((stream, made[-1] if made else None, refusals, last, (time.monotonic() - opened) * 1000))
    finally:
        bus.close()


@contextmanager
def _process(url: str, replicas: int, kind: str, who: str, provision: bool) -> Iterator[Connection]:
    spawn = multiprocessing.get_context("spawn")
    here, there = spawn.Pipe()
    process = spawn.Process(target=_opener, args=(there, url, replicas, kind, who, provision), daemon=True)
    process.start()
    there.close()
    try:
        assert here.recv() == "ready"
        yield here
    finally:
        process.kill()
        process.join(10)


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
    process = subprocess.Popen([sys.executable, "-c", NOISE, near, far], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout and process.stdout.readline().strip() == "on"
        yield
        assert process.poll() is None, "the noise ended"
    finally:
        process.kill()
        process.wait(10)


def _bus(url: str) -> nats.NatsBus:
    return nats.open_bus(BusConfig(backend="nats", url=url))


def _leading(url: str) -> int:
    bus = _bus(url)
    try:
        bus.state("asked")
        return int(bus._loop.run(bus._js.stream_info("KV_asked")).cluster.leader.rpartition("-")[2])
    finally:
        bus.close()


def _played(servers: list[str], far: int, near: int, kind: str, replicas: int, start: str, most: int) -> str:
    """First opens at the server ``far``, second at ``near``: after the first has its store, or both at once."""
    counts: Counter[str] = Counter()
    samples: list[str] = []
    watch = _bus(servers[far])
    try:
        with (
            _process(servers[far], replicas, kind, "first", True) as first,
            _process(servers[near], replicas, kind, "second", start != "joins") as second,
        ):
            stop = time.monotonic() + PLAY_S
            for number in range(most):
                if time.monotonic() >= stop:
                    break
                name = f"play{number}"
                first.send(name)
                if start == "after":
                    answers = {"first": first.recv()}
                    second.send(name)
                    answers["second"] = second.recv()
                else:
                    second.send(name)
                    answers = {"second": second.recv(), "first": first.recv()}
                stream = answers["second"][0]
                leader = watch._loop.run(watch._js.stream_info(stream)).cluster.leader
                for who, at in (("first", far), ("second", near)):
                    _, did_create, refusals, last, took = answers[who]
                    side = "its own" if leader == f"{nats_server.CLUSTER}-{at}" else "another"
                    case = f"{who}, did_create {did_create}, led by {side}"
                    counts[f"{case}: played"] += 1
                    if refusals:
                        counts[f"{case}: REFUSED"] += 1
                        samples.append(f"{stream} {case}: {last} {refusals} times, over after {took:.1f} ms")
                watch._loop.run(watch._js.delete_stream(stream))
    finally:
        watch.close()
    return "\n".join([f"PLAY {kind} {start} {dict(sorted(counts.items()))}", *samples[:SAMPLES]])


@pytest.mark.timeout(240)
@pytest.mark.parametrize("start", ["after", "together", "joins"])
@pytest.mark.parametrize("traffic", ["quiet", "noisy", "late"])
@pytest.mark.parametrize(("size", "replicas"), [(2, 1), (3, 3)], ids=["one-copy", "three-copies"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_second_opener(tmp_path: Path, kind: str, size: int, replicas: int, traffic: str, start: str) -> None:
    late = KINDS[kind][1] if traffic == "late" else ""
    with nats_server.cluster(tmp_path / "cluster", size, late=late) as servers:
        far = _leading(servers[0])
        near = (far + 1) % size
        most = 6 if late else 100_000
        if traffic == "noisy":
            with _noise(servers[near], servers[far]):
                shown = _played(servers, far, near, kind, replicas, start, most)
        else:
            shown = _played(servers, far, near, kind, replicas, start, most)
    pytest.fail(shown)
