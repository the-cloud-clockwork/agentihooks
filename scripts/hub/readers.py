import threading
from collections.abc import Callable
from time import monotonic
from typing import Any, cast

from scripts.events.nats import NatsBus
from scripts.hub.registry import Registry, durable
from scripts.swarm.store import RedisStore


class States:
    def __init__(self, source: Callable[[], RedisStore]) -> None:
        self._source = source
        self._states: dict[str, str | None] = {}
        self._until = 0.0
        self._lock = threading.Lock()

    def __call__(self, swarms: list[str]) -> dict[str, str | None]:
        with self._lock:
            if monotonic() >= self._until or any(swarm not in self._states for swarm in swarms):
                source = self._source()
                with cast(Any, source.redis).pipeline(transaction=False) as batch:
                    for swarm in swarms:
                        batch.hget(source.key(swarm, "config"), "state")
                    values = batch.execute()
                self._states = dict(zip(swarms, values, strict=True))
                self._until = monotonic() + 1.0
            return self._states.copy()


def configure(bus: NatsBus, reactors: Registry, source: Callable[[], RedisStore]) -> None:
    bus.select_swarms(States(source), tuple(durable(reactor) for reactor in reactors))
