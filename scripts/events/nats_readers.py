import threading
import time
from collections.abc import Callable, Coroutine, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from nats.js import JetStreamContext
from nats.js.api import ConsumerInfo
from nats.js.errors import NotFoundError

from .bus import NoStream, StateConflict, StateStore
from .resource_names import legacy_stream_name
from .subjects import consumer_name, stream_name

MISSING_MS = 3_600_000


def wall_ms() -> int:
    return int(time.time() * 1000)


class Readers:
    def __init__(
        self,
        run: Callable[[Coroutine[Any, Any, Any]], Any],
        js: JetStreamContext,
        positions: StateStore,
        source: Callable[[list[str]], Mapping[str, str | None]],
        durables: tuple[str, ...],
    ) -> None:
        self._run, self._js, self._positions = run, js, positions
        self._source, self._durables = source, frozenset(durables)
        self._active: set[str] = set()
        self._retired: set[str] = set()
        self._missing: dict[str, int] = {}
        self._known: set[str] = set()
        self._lock = threading.RLock()

    def select(self, swarms: list[str]) -> list[str]:
        states = self._source(swarms)
        if swarms and not any(states.values()):
            raise RuntimeError("no swarm record was readable; reader cleanup is withheld")
        with self._lock:
            active = {swarm for swarm in swarms if states.get(swarm) not in {None, "stopped", "drained"}}
            self._active = active
            self._retired.difference_update(active)
            for swarm in swarms:
                state = states.get(swarm)
                if state is not None:
                    if swarm not in self._known or swarm in self._missing:
                        key = f"reader-missing.{swarm.encode().hex()}"
                        saved = self._positions.get(key)
                        if saved is not None:
                            self._positions.delete(key, saved.revision)
                        self._missing.pop(swarm, None)
                        self._known.add(swarm)
                    ended = state in {"stopped", "drained"}
                else:
                    self._known.discard(swarm)
                    first = self._missing.get(swarm)
                    if first is None:
                        first = self._save(f"reader-missing.{swarm.encode().hex()}", wall_ms(), earliest=True)
                        self._missing[swarm] = first
                    ended = wall_ms() - first >= MISSING_MS
                if ended and swarm not in self._retired:
                    self._retire(swarm)
                    self._retired.add(swarm)
            return [swarm for swarm in swarms if swarm in active]

    @contextmanager
    def binding(self, swarm: str | None) -> Generator[None, None, None]:
        with self._lock:
            if swarm is not None and swarm not in self._active:
                raise NoStream(f"hub readers of swarm {swarm!r} are closed")
            yield

    def resume(self, stream: str, durable: str) -> int | None:
        if durable not in self._durables:
            return None
        saved = self._positions.get(self._key(stream, durable))
        return None if saved is None else int(saved.value) + 1

    @staticmethod
    def _key(stream: str, durable: str) -> str:
        return f"reader-position.{stream}.{consumer_name(durable)}"

    def _save(self, key: str, floor: int, earliest: bool = False) -> int:
        store: StateStore = self._positions
        for _ in range(10):
            entry = store.get(key)
            value = floor if entry is None else (min if earliest else max)(floor, int(entry.value))
            if entry is not None and value == int(entry.value):
                return value
            try:
                if entry is None:
                    store.create(key, str(value).encode())
                else:
                    store.update(key, str(value).encode(), entry.revision)
                return value
            except StateConflict:
                continue
        raise StateConflict(f"reader checkpoint {key!r} remained busy")

    def _retire(self, swarm: str) -> None:
        from .nats_names import LEGACY_CONSUMER, existing_stream

        stream = self._run(existing_stream(self._js, stream_name(swarm, "EVENTS"), legacy_stream_name(swarm, "EVENTS")))
        for durable in self._durables:
            names = {consumer_name(durable)}
            if LEGACY_CONSUMER.fullmatch(durable):
                names.add(durable)
            for name in names:
                info: ConsumerInfo
                try:
                    info = self._run(self._js.consumer_info(stream, name))
                except NotFoundError:
                    continue
                if info.ack_floor is None:
                    raise RuntimeError(f"reader {name!r} has no acknowledged floor; cleanup is withheld")
                self._save(self._key(stream, durable), info.ack_floor.stream_seq)
                try:
                    self._run(self._js.delete_consumer(stream, name))
                except NotFoundError:
                    continue
