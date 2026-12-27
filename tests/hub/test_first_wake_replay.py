"""Replay of a hub roll over many swarms: the time from each reader's lease to its first read of each swarm."""

import asyncio
import statistics
import threading
import time
import warnings
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats, nats_scope, scope
from scripts.events.config import BusConfig
from scripts.hub import lease, registry, runner
from tests.events import nats_server

pytestmark = pytest.mark.unit

SWARMS = [f"replay-{index:02d}" for index in range(37)]
LIMIT_S = 60.0
PREPARING = 4


def _quiet(reactor: registry.Reactor) -> registry.Reactor:
    return replace(reactor, handler=lambda event: None, poll=None)


def _table(title: str, rows: list[list[str]]) -> str:
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines = [" | ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)) for row in rows]
    return "\n".join([title, *lines])


@contextmanager
def _served(root: Path, servers: int) -> Iterator[str]:
    if servers == 1:
        with nats_server.running(root / "nats") as url:
            yield url
        return
    with nats_server.cluster(root / "servers", servers) as urls:
        yield urls[0]


@pytest.mark.parametrize("servers", [1, 3])
@pytest.mark.parametrize("write_ms", [0, 20, 50, 200])
@pytest.mark.parametrize("change", ["before", "after"])
def test_replay(change: str, write_ms: int, servers: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    leases: dict[str, float] = {}
    reads: dict[str, dict[str, float]] = defaultdict(dict)
    binds: dict[str, dict[str, float]] = defaultdict(dict)
    rounds: dict[str, int] = defaultdict(int)
    calls: dict[str, list[float]] = defaultdict(list)
    guard = threading.Lock()
    monkeypatch.setattr(nats_scope, "SCOPED_STATE_BUCKETS", ())
    if change == "before":
        monkeypatch.setattr(scope.MergedConsumer, "_bind_new", lambda self, logs: None)
    with _served(tmp_path, servers) as url:
        config = BusConfig(backend="nats", url=url, scoped=True)
        old = nats.open_bus(config)
        began = time.monotonic()
        reactors = [_quiet(reactor) for reactor in registry.configured(old)]

        def prepare(swarm: str) -> None:
            view = old.for_swarm(swarm)
            for reactor in reactors:
                view.events.consumer(registry.durable(reactor), reactor.subject, reactor.policy)

        with ThreadPoolExecutor(PREPARING) as pool:
            list(pool.map(prepare, SWARMS))
        prepared = time.monotonic() - began
        old.close()

        acquire, consumer = lease.Lease.acquire, nats.NatsEventLog.consumer
        fetch, turn = nats.NatsConsumer.fetch, runner.HubRunner._pass
        info, add = nats.JetStreamContext.consumer_info, nats.JetStreamContext.add_consumer

        def acquired(self: lease.Lease) -> bool:
            held = acquire(self)
            if held:
                leases.setdefault(self.name.removeprefix("reactor."), time.monotonic())
            return held

        def bound(self: Any, durable: str, subject: str, policy: Any = None) -> Any:
            start = time.monotonic()
            found = consumer(self, durable, subject, policy)
            with guard:
                binds[durable.removeprefix("hub-")][self._swarm or "legacy"] = time.monotonic() - start
            return found

        def fetched(self: Any, batch: int, timeout_ms: int) -> Any:
            name = self._identity.removeprefix("events.hub-")
            with guard:
                reads[name].setdefault(self._swarm or "legacy", time.monotonic())
            return fetch(self, batch, timeout_ms)

        def turned(self: Any, reactor: Any, batch: int, timeout_ms: int) -> Any:
            rounds[reactor.name] += 1
            return turn(self, reactor, batch, timeout_ms)

        async def asked(self: Any, *args: Any, **kwargs: Any) -> Any:
            start = time.monotonic()
            try:
                return await info(self, *args, **kwargs)
            finally:
                calls["consumer_info"].append(time.monotonic() - start)

        async def added(self: Any, *args: Any, **kwargs: Any) -> Any:
            start = time.monotonic()
            await asyncio.sleep(write_ms / 1000)
            try:
                return await add(self, *args, **kwargs)
            finally:
                calls["add_consumer"].append(time.monotonic() - start)

        monkeypatch.setattr(lease.Lease, "acquire", acquired)
        monkeypatch.setattr(nats.NatsEventLog, "consumer", bound)
        monkeypatch.setattr(nats.NatsConsumer, "fetch", fetched)
        monkeypatch.setattr(runner.HubRunner, "_pass", turned)
        monkeypatch.setattr(nats.JetStreamContext, "consumer_info", asked)
        monkeypatch.setattr(nats.JetStreamContext, "add_consumer", added)

        new = nats.open_bus(config)
        opening = time.monotonic()
        closed = new.open_swarms(20.0)
        opened = time.monotonic() - opening
        calls.clear()
        hub = runner.HubRunner(new, registry.Registry(detached=reactors), "new")
        names = [reactor.name for reactor in reactors]
        hub.run_once()
        stop = time.monotonic() + LIMIT_S
        while time.monotonic() < stop and any(len(reads[name]) <= len(SWARMS) for name in names):
            time.sleep(0.2)
        hub.stop()
        new.close()

    waits = {
        name: {swarm: at - leases[name] for swarm, at in reads[name].items()} or {"none": LIMIT_S} for name in names
    }
    head = ["reader", "swarms read", "first s", "median s", "last s", "binding s", "rounds"]
    rows = [head] + [
        [
            name,
            str(len(waits[name])),
            f"{min(waits[name].values()):.2f}",
            f"{statistics.median(waits[name].values()):.2f}",
            f"{max(waits[name].values()):.2f}",
            f"{sum(binds[name].values()):.2f}",
            str(rounds[name]),
        ]
        for name in names
    ]
    swarms = [["swarm", "median s", "last s"]] + [
        [
            swarm,
            f"{statistics.median(waits[name].get(swarm, LIMIT_S) for name in names):.2f}",
            f"{max(waits[name].get(swarm, LIMIT_S) for name in names):.2f}",
        ]
        for swarm in ["legacy", *SWARMS]
    ]
    asks = [
        f"{what}: {len(took)} calls, median {statistics.median(took) * 1000:.1f} ms, "
        f"p95 {sorted(took)[int(len(took) * 0.95)] * 1000:.1f} ms"
        for what, took in calls.items()
        if took
    ]
    said = "\n\n".join(
        [
            f"REPLAY {change} the change, {servers} servers, added write delay {write_ms} ms, {len(names)} readers, {len(SWARMS)} swarms, prepared in "
            f"{prepared:.0f} s, swarms opened in {opened:.1f} s, closed {closed}",
            _table("per reader, seconds after its lease", rows),
            _table("per swarm, seconds after the lease over all readers", swarms),
            "\n".join(asks),
        ]
    )
    warnings.warn(said, stacklevel=1)
    assert all(len(waits[name]) == len(SWARMS) + 1 for name in names)
