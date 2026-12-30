import itertools
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, replace
from typing import cast

from .bus import NO_RESPONDERS, Bus, Delivery, EventLog, PayloadTooLarge, StateConflict, StateEntry, WorkQueue
from .config import BusConfig, QueuePolicy
from .dead import dead_letter
from .envelope import Envelope
from .scope import RoutedLog, ScopedLog, ScopedQueue, queue_lane
from .subjects import PREFIX, STOPS, in_swarm
from .subjects import subject as event_subject

Clock = Callable[[], int]


def _monotonic_ms() -> int:
    return time.monotonic_ns() // 1_000_000


def _wall_ms() -> int:
    return time.time_ns() // 1_000_000


def subject_matches(pattern: str, subject: str) -> bool:
    want, have = pattern.split("."), subject.split(".")
    for index, token in enumerate(want):
        if token == ">":
            return len(have) > index
        if index == len(have) or token not in ("*", have[index]):
            return False
    return len(want) == len(have)


class _Runtime:
    def __init__(self, clock: Clock, wall: Clock = _wall_ms) -> None:
        self.clock = clock
        self.wall = wall
        self.cond = threading.Condition()
        self.closed = False
        self.handlers: list[tuple[str, Callable[[str, bytes], bytes]]] = []

    def require_open(self) -> None:
        if self.closed:
            raise RuntimeError("bus is closed")


class _Dedupe:
    def __init__(self, window_ms: int, clock: Clock):
        self._window_ms = window_ms
        self._clock = clock
        self._seen: dict[str, int] = {}

    def first(self, event_id: str) -> bool:
        now = self._clock()
        self._seen = {key: at for key, at in self._seen.items() if now - at < self._window_ms}
        if event_id in self._seen:
            return False
        self._seen[event_id] = now
        return True


@dataclass(eq=False)
class _Message:
    event: Envelope
    attempt: int = 0
    ready_at: int = 0
    settled: bool = False


class MemoryDelivery:
    def __init__(self, pending: "_Pending", message: _Message):
        self._pending = pending
        self._message = message
        self.event = message.event
        self.attempt = message.attempt

    def ack(self) -> None:
        self._pending.settle(self._message, self.attempt)

    def nak(self, delay_ms: int = 0) -> None:
        self._pending.retry(self._message, self.attempt, delay_ms)

    def term(self) -> None:
        self._pending.settle(self._message, self.attempt)

    def release(self, delay_ms: int) -> None:
        self._pending.release(self._message, self.attempt, delay_ms)


class _Pending:
    def __init__(
        self,
        runtime: _Runtime,
        policy: QueuePolicy,
        source: Callable[[], Iterable[Envelope]],
        dead: EventLog | None,
        identity: str,
    ) -> None:
        self._runtime = runtime
        self._policy = policy
        self._source = source
        self._dead = dead
        self._identity = identity
        self._messages: list[_Message] = []
        self._copied = itertools.count()

    def add(self, event: Envelope) -> None:
        self._messages.append(_Message(event))

    def withdraw(self, stale: Callable[[Envelope], bool]) -> int:
        with self._runtime.cond:
            removed = [message for message in self._messages[::-1] if not message.settled and stale(message.event)]
            for message in removed:
                message.settled = True
            self._messages = [message for message in self._messages if not message.settled]
            return len(removed)

    def recall(self, moving: Callable[[Envelope, bool], bool]) -> dict[str, str]:
        with self._runtime.cond:
            copies: dict[str, str] = {}

            def leaves(message: _Message) -> bool:
                taken = message.attempt > 0
                if not moving(message.event, taken):
                    return False
                copies[message.event.id] = "" if taken else f"release:{next(self._copied)}"
                return True

            for message in self._messages[::-1]:
                message.settled = message.settled or leaves(message)
            self._messages = [message for message in self._messages if not message.settled]
            return copies

    def take(self, batch: int, timeout_ms: int) -> list[MemoryDelivery]:
        with self._runtime.cond:
            if not self._runtime.closed and self._ready() is None:
                self._runtime.cond.wait(self._limit_ms(timeout_ms) / 1000)
            taken: list[_Message] = []
            while len(taken) < batch and (message := self._ready(taken)) is not None:
                message.attempt += 1
                message.ready_at = self._runtime.clock() + self._wait_ms(message.attempt)
                taken.append(message)
            return [MemoryDelivery(self, message) for message in taken]

    def settle(self, message: _Message, attempt: int) -> None:
        with self._runtime.cond:
            if message.attempt == attempt:
                message.settled = True

    def retry(self, message: _Message, attempt: int, delay_ms: int) -> None:
        with self._runtime.cond:
            if message.attempt == attempt and not message.settled:
                message.ready_at = self._runtime.clock() + delay_ms
                self._runtime.cond.notify_all()

    def release(self, message: _Message, attempt: int, delay_ms: int) -> None:
        """Hands the delivery back without counting it, so the next take delivers ``attempt`` again."""
        with self._runtime.cond:
            if message.attempt == attempt and not message.settled:
                self.retry(message, attempt, delay_ms)
                message.attempt -= 1

    def _ready(self, taken: list[_Message] = ()) -> _Message | None:
        for event in self._source():
            self.add(event)
        now = self._runtime.clock()
        for message in self._messages:
            if (
                message not in taken
                and not message.settled
                and message.attempt >= self._policy.max_deliver
                and message.ready_at <= now
            ):
                if self._dead is not None:
                    self._dead.publish(
                        f"dead.{message.event.swarm}",
                        dead_letter(message.event, self._identity, message.attempt),
                    )
                message.settled = True
        self._messages = [m for m in self._messages if not m.settled]
        return next((m for m in self._messages if m.ready_at <= now and m not in taken), None)

    def _limit_ms(self, timeout_ms: int) -> int:
        now = self._runtime.clock()
        return max(0, min([timeout_ms, *(m.ready_at - now for m in self._messages)]))

    def _wait_ms(self, attempt: int) -> int:
        backoff = self._policy.backoff_ms
        return backoff[min(attempt, len(backoff)) - 1] if backoff else self._policy.ack_wait_ms


class MemoryConsumer:
    def __init__(self, log: "MemoryEventLog", subject: str, policy: QueuePolicy, durable: str) -> None:
        self.subject = subject
        self.policy = policy
        self._log = log
        self._cursor = 0
        self._pending = _Pending(log.runtime, policy, self._pull, log.dead, f"events.{durable}")
        self.created: int | None = log.runtime.wall()

    def fetch(self, batch: int, timeout_ms: int) -> list[MemoryDelivery]:
        return self._pending.take(batch, timeout_ms)

    def ready(self, batch: int, timeout_ms: int) -> list[MemoryDelivery]:
        return self._pending.take(batch, 0)

    def start_ready(self, batch: int, timeout_ms: int) -> Future[list[Delivery]]:
        pending: Future[list[Delivery]] = Future()
        pending.set_result(list(self.ready(batch, timeout_ms)))
        return pending

    def _pull(self) -> list[Envelope]:
        entries = self._log.entries[self._cursor :]
        self._cursor += len(entries)
        return [event for subject, event in entries if subject_matches(self.subject, subject)]


class MemoryEventLog:
    def __init__(self, runtime: _Runtime, config: BusConfig, dead: EventLog | None):
        self.runtime = runtime
        self.dead = dead
        self.entries: list[tuple[str, Envelope]] = []
        self._config = config
        self._dedupe = _Dedupe(config.dedupe_window_ms, runtime.clock)
        self._consumers: dict[str, MemoryConsumer] = {}

    def publish(self, subject: str, event: Envelope) -> bool:
        with self.runtime.cond:
            self.runtime.require_open()
            if not self._dedupe.first(event.id):
                return False
            self.entries.append((subject, event))
            self.runtime.cond.notify_all()
            return True

    def consumer(self, durable: str, subject: str, policy: QueuePolicy | None = None) -> MemoryConsumer:
        policy = policy or self._config.queue
        with self.runtime.cond:
            existing = self._consumers.get(durable)
            if existing is None:
                existing = self._consumers[durable] = MemoryConsumer(self, subject, policy, durable)
            elif existing.subject != subject:
                raise ValueError(f"durable consumer {durable!r} filters {existing.subject!r}, not {subject!r}")
            elif existing.policy != policy:
                raise ValueError(f"durable consumer {durable!r} already has another policy")
            return existing


class MemoryWorkQueue:
    def __init__(self, runtime: _Runtime, policy: QueuePolicy, dedupe_window_ms: int, dead: EventLog, name: str):
        self.policy = policy
        self._runtime = runtime
        self._dedupe = _Dedupe(dedupe_window_ms, runtime.clock)
        self._pending = _Pending(runtime, policy, lambda: (), dead, f"queue.{name}")

    def offer(self, event: Envelope, copy: str = "") -> bool:
        with self._runtime.cond:
            self._runtime.require_open()
            if not self._dedupe.first(copy or event.id):
                return False
            self._pending.add(event)
            self._runtime.cond.notify_all()
            return True

    def take(self, timeout_ms: int) -> MemoryDelivery | None:
        deliveries = self._pending.take(1, timeout_ms)
        return deliveries[0] if deliveries else None

    def withdraw(self, stale: Callable[[Envelope], bool]) -> int:
        return self._pending.withdraw(stale)

    def recall(self, moving: Callable[[Envelope, bool], bool]) -> dict[str, str]:
        return self._pending.recall(moving)

    def release(self, delivery: Delivery, delay_ms: int) -> None:
        cast(MemoryDelivery, delivery).release(delay_ms)


class MemoryStateStore:
    def __init__(self, runtime: _Runtime):
        self._runtime = runtime
        self._history: list[StateEntry] = []
        self._current: dict[str, StateEntry] = {}

    def get(self, key: str) -> StateEntry | None:
        with self._runtime.cond:
            return self._current.get(key)

    def get_many(self, keys: list[str]) -> list[StateEntry | None]:
        with self._runtime.cond:
            return [self._current.get(key) for key in keys]

    def create(self, key: str, value: bytes) -> int:
        with self._runtime.cond:
            self._runtime.require_open()
            if key in self._current:
                raise StateConflict(f"state key {key!r} exists at revision {self._current[key].revision}")
            return self._put(key, value)

    def update(self, key: str, value: bytes, revision: int) -> int:
        with self._runtime.cond:
            self._runtime.require_open()
            entry = self._current.get(key)
            current = None if entry is None else entry.revision
            if current != revision:
                raise StateConflict(f"state key {key!r} is at revision {current}, not {revision}")
            return self._put(key, value)

    def delete(self, key: str, revision: int) -> int:
        with self._runtime.cond:
            self._runtime.require_open()
            entry = self._current.get(key)
            if entry is None or entry.revision != revision:
                raise StateConflict(f"state key {key!r} is not at revision {revision}")
            del self._current[key]
            return revision

    def watch(self, key: str, from_revision: int = 0) -> Iterator[StateEntry]:
        for index in itertools.count():
            with self._runtime.cond:
                if index == len(self._history):
                    return
                entry = self._history[index]
            if entry.key == key and entry.revision >= from_revision:
                yield entry

    def _put(self, key: str, value: bytes) -> int:
        entry = StateEntry(key=key, value=value, revision=len(self._history) + 1)
        self._history.append(entry)
        self._current[key] = entry
        return entry.revision


class MemoryBus:
    def __init__(
        self,
        config: BusConfig,
        clock: Clock,
        runtime: _Runtime | None = None,
        swarm: str | None = None,
        wall: Clock = _wall_ms,
    ) -> None:
        self._config, self._swarm = config, swarm
        self._owned = runtime is None
        self._runtime = runtime if runtime is not None else _Runtime(clock, wall)
        self._views: dict[str, Bus] = {}
        raw_dead = MemoryEventLog(self._runtime, config, None)
        self._legacy_dead = raw_dead
        self.dead = ScopedLog(raw_dead, swarm, "dead") if swarm is not None else raw_dead
        raw_events = MemoryEventLog(self._runtime, config, self.dead)
        self._legacy_events = raw_events
        self.events = ScopedLog(raw_events, swarm, "events") if swarm is not None else raw_events
        raw_stops = MemoryEventLog(self._runtime, config, cast(EventLog, self.dead))
        self._legacy_stops = raw_stops
        self.lab_heads = MemoryEventLog(self._runtime, config, cast(EventLog, raw_dead))
        self.stops = ScopedLog(cast(EventLog, raw_stops), swarm, STOPS.lower()) if swarm is not None else raw_stops
        if config.scoped:
            self.events = RoutedLog(
                lambda owner: self.for_swarm(owner).events, lambda: self._logs("events"), config.queue
            )
            self.dead = RoutedLog(lambda owner: self.for_swarm(owner).dead, lambda: self._logs("dead"), config.queue)
            self.stops = RoutedLog(lambda owner: self.for_swarm(owner).stops, lambda: self._logs("stops"), config.queue)
        self._queues: dict[str, MemoryWorkQueue | ScopedQueue] = {}
        self._buckets: dict[str, MemoryStateStore] = {}

    def for_swarm(self, swarm: str) -> Bus:
        event_subject(swarm, "events")
        with self._runtime.cond:
            self._runtime.require_open()
            if self._swarm is not None and self._swarm != swarm:
                raise ValueError("a scoped bus cannot change its swarm")
            if not self._config.scoped:
                return self
            view = self._views.get(swarm)
            if view is None:
                view = self._views[swarm] = MemoryBus(
                    replace(self._config, scoped=False), self._runtime.clock, self._runtime, swarm
                )
            return view

    def _logs(self, kind: str) -> list[EventLog]:
        with self._runtime.cond:
            self._runtime.require_open()
            return [getattr(self, f"_legacy_{kind}"), *[getattr(view, kind) for view in self._views.values()]]

    def queue(self, name: str, policy: QueuePolicy) -> WorkQueue:
        if self._config.scoped:
            parts = name.split(".")
            if len(parts) != 4 or parts[0] != PREFIX or parts[2] != "ready":
                raise ValueError("select a swarm before opening a scoped queue")
            return self.for_swarm(parts[1]).queue(name, policy)
        if self._swarm is not None:
            name = queue_lane(self._swarm, name)
        with self._runtime.cond:
            self._runtime.require_open()
            queue = self._queues.get(name)
            if queue is None:
                identity = f"swarm.{self._swarm}.ready.{name}" if self._swarm is not None else name
                queue = MemoryWorkQueue(self._runtime, policy, self._config.dedupe_window_ms, self.dead, identity)
                if self._swarm is not None:
                    queue = ScopedQueue(queue, self._swarm, policy)
                self._queues[name] = queue
            elif queue.policy != policy:
                raise ValueError(f"work queue {name!r} already has another policy")
            return queue

    def state(self, bucket: str) -> MemoryStateStore:
        with self._runtime.cond:
            self._runtime.require_open()
            return self._buckets.setdefault(bucket, MemoryStateStore(self._runtime))

    def serve(
        self,
        subject: str,
        queue: str,
        handler: Callable[[str, bytes], bytes],
        wait_ms: int | None = None,
        refusal: Callable[[str, bytes, PayloadTooLarge], bytes] | None = None,
    ) -> None:
        with self._runtime.cond:
            self._runtime.require_open()
            self._runtime.handlers.append((subject, handler))

    def request(self, subject: str, data: bytes, timeout_ms: int) -> bytes:
        if self._swarm is not None and not in_swarm(self._swarm, subject):
            raise ValueError(f"a scoped bus cannot request outside swarm {self._swarm!r}")
        with self._runtime.cond:
            self._runtime.require_open()
            handler = next((h for pattern, h in self._runtime.handlers if subject_matches(pattern, subject)), None)
        if handler is None:
            raise TimeoutError(f"{NO_RESPONDERS} {subject!r}")
        return handler(subject, data)

    def close(self) -> None:
        if self._owned:
            with self._runtime.cond:
                self._runtime.closed = True
                self._runtime.cond.notify_all()


def open_bus(config: BusConfig, clock: Clock = _monotonic_ms, wall: Clock = _wall_ms) -> MemoryBus:
    return MemoryBus(config, clock, wall=wall)
