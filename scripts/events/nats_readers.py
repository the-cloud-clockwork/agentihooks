import sys
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Generator, Mapping
from contextlib import contextmanager
from typing import Any, cast

from nats.js import JetStreamContext
from nats.js.api import ConsumerInfo
from nats.js.errors import NotFoundError
from nats.js.kv import KeyValue

from .bus import BusClosed, NoStream, StateConflict, StateStore
from .resource_names import legacy_stream_name
from .subjects import consumer_name, stream_name

MISSING_MS = 3_600_000
AGAIN_MS = 3_600_000
RETIRE_THREAD = "agentihooks-hub-reader-retire"


def wall_ms() -> int:
    return int(time.time() * 1000)


async def _position_rows(store: KeyValue) -> dict[str, bytes]:
    watch = cast(Callable[..., Awaitable[KeyValue.KeyWatcher]], store.watch)
    watcher = await watch("reader-position.>", ignore_deletes=True)
    try:
        rows: dict[str, bytes] = {}
        while (entry := cast(KeyValue.Entry | None, await watcher.updates(timeout=30))) is not None:
            rows[entry.key] = entry.value or b""
        return rows
    finally:
        await watcher.stop()


async def position_counts(js: JetStreamContext) -> dict[str, int]:
    lasting = await _position_rows(await js.key_value("hub-leases"))
    legacy = await _position_rows(await js.key_value("hub-versions"))
    return {
        "lasting": len(lasting),
        "legacy": len(legacy),
        "differing": sum(lasting.get(key) != legacy.get(key) for key in lasting.keys() | legacy.keys()),
    }


class Readers:
    def __init__(
        self,
        run: Callable[[Coroutine[Any, Any, Any]], Any],
        js: JetStreamContext,
        positions: StateStore,
        source: Callable[[list[str]], Mapping[str, str | None]],
        durables: tuple[str, ...],
        lasting: StateStore | None = None,
    ) -> None:
        self._run, self._js, self._positions = run, js, positions
        self._checkpoints = (positions,) if lasting is None else (lasting, positions)
        self._source, self._durables = source, frozenset(durables)
        self._active: set[str] = set()
        self._retired: set[str] = set()
        self._ended: set[str] = set()
        self._again: dict[str, int] = {}
        self._told: set[str] = set()
        self._retiring: str | None = None
        self._worker: threading.Thread | None = None
        self._missing: dict[str, int] = {}
        self._known: set[str] = set()
        self._lock = threading.RLock()

    def select(self, swarms: list[str]) -> list[str]:
        """The swarms whose readers are open. An ended swarm's readers are retired beside the round, so a delete the
        server refuses or holds never reaches the running swarms; one that runs again opens once its delete ended."""
        states = self._source(swarms)
        if swarms and not any(states.values()):
            raise RuntimeError("no swarm record was readable; reader cleanup is withheld")
        with self._lock:
            running = {swarm for swarm in swarms if states.get(swarm) not in {None, "stopped", "drained"}}
            working = self._worker is not None and self._worker.is_alive()
            self._active = running - {self._retiring if working else None}
            self._retired -= running
            self._ended -= running
            self._ended = {swarm for swarm in swarms if self._over(swarm, states.get(swarm))}
            if not working and self._due() is not None:
                self._worker = threading.Thread(target=self._retire_due, name=RETIRE_THREAD, daemon=True)
                self._worker.start()
            return [swarm for swarm in swarms if swarm in self._active]

    def _over(self, swarm: str, state: str | None) -> bool:
        key = f"reader-missing.{swarm.encode().hex()}"
        if state is not None:
            if swarm not in self._known or swarm in self._missing:
                saved = self._positions.get(key)
                if saved is not None:
                    self._positions.delete(key, saved.revision)
                self._missing.pop(swarm, None)
                self._known.add(swarm)
            return state in {"stopped", "drained"}
        self._known.discard(swarm)
        first = self._missing.get(swarm)
        if first is None:
            first = self._missing[swarm] = self._save(key, wall_ms(), earliest=True)
        return wall_ms() - first >= MISSING_MS

    def _due(self) -> str | None:
        now = wall_ms()
        return next(
            (swarm for swarm in sorted(self._ended - self._retired) if self._again.get(swarm, now) <= now), None
        )

    def _next(self) -> str | None:
        with self._lock:
            self._retiring = self._due()
            return self._retiring

    def _retire_due(self) -> None:
        while (swarm := self._next()) is not None:
            try:
                clear = self._retire(swarm)
            except Exception as error:
                self._put_off(swarm, f"swarm {swarm!r}", error)
                continue
            with self._lock:
                if clear and swarm in self._ended:
                    self._retired.add(swarm)

    def _put_off(self, swarm: str, what: str, error: Exception) -> None:
        with self._lock:
            self._again[swarm] = wall_ms() + AGAIN_MS
        if what not in self._told and not isinstance(error, BusClosed):
            self._told.add(what)
            reason = f"{type(error).__name__}: {error}"
            print(f"hub: retiring {what} failed, tried again in an hour: {reason}", file=sys.stderr, flush=True)

    @contextmanager
    def binding(self, swarm: str | None) -> Generator[None, None, None]:
        with self._lock:
            if swarm is not None and swarm not in self._active:
                raise NoStream(f"hub readers of swarm {swarm!r} are closed")
            yield

    def resume(self, stream: str, durable: str) -> int | None:
        if durable not in self._durables:
            return None
        floor = self._floor(self._key(stream, durable))
        return None if floor is None else floor + 1

    @staticmethod
    def _key(stream: str, durable: str) -> str:
        return f"reader-position.{stream}.{consumer_name(durable)}"

    def _floor(self, key: str) -> int | None:
        values = [int(entry.value) for store in self._checkpoints if (entry := store.get(key)) is not None]
        return max(values, default=None)

    def _floors(self, stream: str) -> dict[str, int]:
        keys = [self._key(stream, durable) for durable in sorted(self._durables)]
        floors: dict[str, int] = {}
        for store in self._checkpoints:
            for key, entry in zip(keys, store.get_many(keys), strict=True):
                if entry is not None:
                    floor = int(entry.value)
                    floors[key] = max(floors.get(key, floor), floor)
        return floors

    def _save_position(self, key: str, floor: int | None = None, saved: int | None = None) -> None:
        saved = self._floor(key) if saved is None else saved
        if saved is not None:
            floor = saved if floor is None else max(saved, floor)
        if floor is None:
            return
        for _ in range(10):
            values = [self._save(key, floor, store=store) for store in self._checkpoints]
            floor = max(values)
            if min(values) == floor:
                return
        raise StateConflict(f"reader checkpoint {key!r} did not converge")

    def _save(self, key: str, floor: int, earliest: bool = False, store: StateStore | None = None) -> int:
        store = self._positions if store is None else store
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

    def _retire(self, swarm: str) -> bool:
        """Whether every lasting reader of the swarm is gone. A refusal of one leaves the others to be tried, since the
        right to delete is granted for each; a swarm that runs again keeps the readers it still has."""
        from .nats_names import LEGACY_CONSUMER, existing_stream

        stream = self._run(existing_stream(self._js, stream_name(swarm, "EVENTS"), legacy_stream_name(swarm, "EVENTS")))
        floors = self._floors(stream)
        clear = True
        for durable in sorted(self._durables):
            names = {consumer_name(durable)}
            if LEGACY_CONSUMER.fullmatch(durable):
                names.add(durable)
            for name in sorted(names):
                with self._lock:
                    if swarm not in self._ended:
                        return False
                try:
                    self._remove(stream, durable, name, floors.get(self._key(stream, durable)))
                except NotFoundError:
                    continue
                except Exception as error:
                    prefix = self._js._prefix  # pyright: ignore[reportPrivateUsage]
                    self._put_off(swarm, f"swarm {swarm!r} at {prefix}.CONSUMER.DELETE.{stream}.{name}", error)
                    clear = False
        return clear

    def _remove(self, stream: str, durable: str, name: str, saved: int | None = None) -> None:
        key = self._key(stream, durable)
        try:
            info: ConsumerInfo = self._run(self._js.consumer_info(stream, name))
        except NotFoundError:
            self._save_position(key, saved=saved)
            raise
        if info.ack_floor is None:
            raise RuntimeError(f"reader {name!r} has no acknowledged floor; cleanup is withheld")
        self._save_position(key, info.ack_floor.stream_seq, saved)
        self._run(self._js.delete_consumer(stream, name))
