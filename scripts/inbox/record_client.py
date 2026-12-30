"""One client for every key the swarm keeps, which answers the commands of redis-py from NATS records.

One record in NATS, the gate, says whether the keys are there. Release 2.17.1581, the last one that could keep them in a
Redis, can still move them out, so the gate is read again and again and a client refuses once it says anything else.
"""

import contextlib
import fnmatch
import os
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from functools import partial
from importlib import import_module
from typing import Any, cast

from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.inbox import record_bell, record_commands
from scripts.inbox.record_buckets import Stores
from scripts.inbox.record_layout import head_of
from scripts.inbox.record_step import step as step
from scripts.inbox.record_store import STEP, Answering, BucketRecords, Call, Commands, RecordStore, as_redis, joined
from scripts.inbox.records import GATE, Moment, Records, Step
from scripts.storage.errors import (
    Changed,
    LockFailed,
    LockLost,
    NoSettings,
    NotPermitted,
    StoreError,
    StoreGone,
    StoreRefused,
)
from scripts.swarm import tenure

ON_RECORDS = "records"
NOT_OPEN = (
    "the swarm's keys are not open in NATS records, whose gate says {side}. Keys that are still in a Redis move with "
    "release 2.17.1581, the last one that carries the move command, as docs/getting-started/kubernetes-quick-start.md "
    "says; a store nobody set up is opened by a process with AGENTIHOOKS_SWARM_STORE_CREATE=1"
)
MEMO_S = 1.0
TRUSTED_S = 30.0
LOCK_PAUSE_S = 0.1
WAIT_S = 1.0
LISTENED_S = 10.0
SLICE = 400


def side_of(gate: bytes | None) -> str:
    """The side a gate record names; a held one names no side a client may use."""
    return gate.decode().split()[0] if gate else "nothing"


def open_records() -> Answering:
    """The store's two buckets, over the one connection this process keeps to its root bus."""
    from scripts.events.config import NO_NATS, BusConfig, creates_store, store_environ

    environ = store_environ()
    config = BusConfig.from_environ(environ)
    if config.backend != "nats":
        raise NoSettings(NO_NATS)
    state: Any = import_module("scripts.events.state")
    records = Answering(state._root(replace(config, scoped=False)), BUCKET, LOGIN_BUCKET)
    if creates_store(environ):
        _create(records, config.replicas, environ)
    return records


def _create(records: Answering, replicas: int, environ: Mapping[str, str]) -> None:
    """Make the buckets of a store nobody set up and open its gate; a gate that says anything is left as it is. The
    gate is read again once the buckets are there: the first read also fails on a server that does not answer yet."""
    try:
        if records.get(GATE).value is not None:
            return
    except StoreGone:
        pass
    records.provision(replicas)
    if records.get(GATE).value is None:
        from scripts.inbox import old_volume

        old_volume.refuse(environ)
    records.run(_opened)


def _opened(step: Step) -> None:
    if step.get(GATE) is None:
        step.put(GATE, ON_RECORDS.encode())


class StoreClient:
    def __init__(self, records: Callable[[], BucketRecords]) -> None:
        self.opens = records
        self._open, self._read_at = False, Moment()
        self._stores: dict[int, Stores] = {}

    @property
    def store(self) -> Stores:
        """The store over the connection of this process; a forked child opens its own."""
        pid = os.getpid()
        if pid not in self._stores:
            with as_redis():
                self._stores[pid] = Stores(self.opens())
        return self._stores[pid]

    def on_records(self, believed_s: float = MEMO_S) -> bool:
        """True while the gate says the keys are here, a refusal once it does not. An answer is used for believed_s; one
        that cannot be read again is trusted for TRUSTED_S. A host that slept meanwhile trusts neither."""
        if self._open and self._read_at.within(believed_s):
            return True
        asked = Moment.now()
        try:
            side = side_of(self.store.records.get(GATE).value)
        except StoreError:
            if self._open and self._read_at.within(TRUSTED_S):
                return True
            raise
        self._open, self._read_at = side == ON_RECORDS, asked
        if not self._open:
            raise StoreGone(NOT_OPEN.format(side=side))
        return True

    @property
    def tells_moves(self) -> bool:
        """Whether moved can answer for this login."""
        return cast(Records, self.store.records).tells_moves

    def moved(self, keys: Iterable[str], after: int) -> tuple[bool, int]:
        """Whether one of keys changed after the sequence after, in one question, and the sequence the next question
        goes on from. The gate is one of the keys, so no change is an answer of the gate too."""
        asked = Moment.now()
        moved, upto = cast(Records, self.store.records).moved([head_of(key) for key in keys], after)
        if not moved:
            self._read_at = asked
        return moved, upto

    def answers(self) -> bool:
        """Whether NATS answers for the keys now, whatever was read before."""
        return side_of(self.store.records.get(GATE).value) == ON_RECORDS

    def close(self) -> None:
        """Nothing to end: every client of a process shares its one connection to the bus."""

    def cuts(self) -> int:
        """How often the connection to NATS was lost."""
        return record_bell.cuts(self.store.records.bus)

    def forget(self) -> None:
        """Drop what was kept of earlier reads of the records."""
        self.store.forget()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name not in record_commands.COMMANDS:
            raise NotImplementedError(f"the swarm's keys are in NATS, where {name} has no answer")

        def command(*args: Any, **kwargs: Any) -> Any:
            return self._one((name, args, kwargs))

        return command

    def _one(self, call: Call) -> Any:
        self.on_records()
        return (self.store.read if call[0] in record_commands.READS else self.store.transact)([call])[0]

    def run_step(self, body: Callable[[Commands], Any], keys: Sequence[str] = ()) -> Any:
        return self._one((STEP, (body, keys), {}))

    def run_as_one[T](self, body: Callable[[], T], keys: Iterable[str], checked: bool) -> T:
        self.on_records()
        return self.store.as_one(body, keys, checked)

    def keys(self, pattern: str = "*") -> list[str]:
        self.on_records()
        return self.store.scan(pattern)

    def scan_iter(self, match: str | None = None, count: int | None = None, _type: str | None = None) -> Iterator[str]:
        self.on_records()
        return iter(self.store.scan(match or "*", _type))

    def scan(
        self, cursor: int = 0, match: str | None = None, count: int | None = None, _type: str | None = None
    ) -> tuple[int, list[str]]:
        """One page holds everything, so the cursor is at its end after it."""
        self.on_records()
        return 0, self.store.scan(match or "*", _type)

    def key_names(self, pattern: str) -> list[str]:
        """The keys below a pattern that ends in :*, by name alone, for a caller that lists many and reads them itself."""
        self.on_records()
        return self.store.key_names(pattern)

    def hscan(self, name: str, cursor: int = 0, match: str | None = None, count: int | None = None) -> Any:
        found: dict[str, str] = self._one(("hgetall", (name,), {}))
        return 0, {field: value for field, value in found.items() if _matches(field, match)}

    def hash_page(
        self, name: str, cursor: int = 0, match: str | None = None, count: int = 100
    ) -> tuple[int, dict[str, str]]:
        self.on_records()
        after, found = self.store.hash_page(name, int(cursor), max(count, 1))
        return after, {field: value for field, value in found.items() if _matches(field, match)}

    def hscan_iter(self, name: str, match: str | None = None, count: int | None = None) -> Iterator[tuple[str, str]]:
        cursor = 0
        while True:
            cursor, found = self.hscan(name, cursor, match=match, count=count)
            yield from found.items()
            if not cursor:
                return

    def zscan_iter(self, name: str, match: str | None = None, count: int | None = None) -> Iterator[tuple[str, float]]:
        rows: list[tuple[str, float]] = self._one(("zrange", (name, 0, -1), {"withscores": True}))
        return (row for row in rows if _matches(row[0], match))

    def publish(self, channel: str, message: Any) -> int:
        self.on_records()
        if (held := joined()) is not None:
            held.after.append(partial(record_bell.publish, self.store.records.bus, channel, message))
            return 0
        record_bell.publish(self.store.records.bus, channel, message)
        return 0

    def pubsub(self, **options: Any) -> Any:
        self.on_records()
        return Listener(self, record_bell.Bell(self.store.records.bus))

    def lock(self, name: str, timeout: float | None = None, blocking_timeout: float | None = None) -> Any:
        self.on_records()
        return Lock(self, name, timeout, blocking_timeout)

    def pipeline(self, transaction: bool = True) -> "StorePipeline":
        return StorePipeline(self, transaction)

    def transaction(self, func: Callable[[Any], Any], *watches: str, **options: Any) -> Any:
        """func run on a pipeline that watches watches, again while one of them changed, as redis-py does."""
        while True:
            with self.pipeline() as pipe:
                try:
                    if watches:
                        pipe.watch(*watches)
                    value = func(pipe)
                    answers = pipe.execute()
                    return value if options.get("value_from_callable") else answers
                except Changed:
                    if delay := options.get("watch_delay"):
                        time.sleep(delay)


class Listener:
    """A subscription. Once the gate no longer says the keys are here it fails as a cut connection does, so whoever
    listens subscribes again."""

    def __init__(self, client: StoreClient, held: Any) -> None:
        self._client, self._held = client, held

    def __enter__(self) -> "Listener":
        return self

    def __exit__(self, *raised: object) -> None:
        self._held.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._held, name)

    def get_message(self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0) -> Any:
        """The next message. A long wait goes in turns of WAIT_S, so it ends soon after a cut, and reads the gate each
        LISTENED_S."""
        stop = float("inf") if timeout is None else time.monotonic() + timeout
        while True:
            self._client.on_records(LISTENED_S)
            wait_s = max(0.0, min(WAIT_S, stop - time.monotonic()))
            found = self._held.get_message(ignore_subscribe_messages=ignore_subscribe_messages, timeout=wait_s)
            if found is not None or time.monotonic() >= stop:
                return found

    def listen(self) -> Iterator[dict[str, Any]]:
        while self._held.subscribed:
            if (found := self.get_message(timeout=1.0)) is not None:
                yield found


def _matches(name: str, pattern: str | None) -> bool:
    return pattern is None or fnmatch.fnmatchcase(name, pattern)


class StorePipeline:
    """A redis-py pipeline over the records."""

    def __init__(self, client: StoreClient, transaction: bool) -> None:
        self.client, self.transaction = client, transaction
        self._watched: Any = None
        self.explicit = False
        self.calls: list[Call] = []

    def __enter__(self) -> "StorePipeline":
        return self

    def __exit__(self, *_: object) -> None:
        self.reset()

    def __len__(self) -> int:
        return len(self.calls)

    def __bool__(self) -> bool:
        return True

    def reset(self) -> None:
        self._watched = None
        self.explicit, self.calls = False, []

    @property
    def _started(self) -> bool:
        return self._watched is not None

    def _start(self) -> None:
        if not self._started:
            self.client.on_records()
            self._watched = self.client.store.step()

    def watch(self, *names: str) -> bool:
        if self.explicit:
            raise StoreError("Cannot issue a WATCH after a MULTI")
        self._start()
        self.client.store.watch(self._watched, names)
        return True

    def unwatch(self) -> bool:
        self.reset()
        return True

    def multi(self) -> None:
        if self.explicit:
            raise StoreError("Cannot issue nested calls to MULTI")
        if self.calls:
            raise StoreError("Commands without an initial WATCH have already been issued")
        self.explicit = True

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_"):
            raise AttributeError(name)

        def command(*args: Any, **kwargs: Any) -> Any:
            return self._add((name, args, kwargs))

        return command

    def run_step(self, body: Callable[[Commands], Any], keys: Sequence[str] = ()) -> Any:
        return self._add((STEP, (body, keys), {}))

    def _add(self, call: Call) -> Any:
        """A command between WATCH and MULTI answers at once; any other waits for execute."""
        if not self._started or self.explicit:
            self.calls.append(call)
            return self
        if call[0] in record_commands.READS:
            return self.client.store.read([call], self._watched)[0]
        if call[0] == STEP or call[0] in record_commands.COMMANDS:
            return self.client.store.transact([call])[0]
        return getattr(self.client, call[0])(*call[1], **call[2])

    def execute(self) -> list[Any]:
        try:
            if not self.calls and not self._started:
                return []
            self._start()
            return self._on_records()
        finally:
            self.reset()

    def _on_records(self) -> list[Any]:
        """Messages are published once the step is stored."""
        for name, _, _ in self.calls:
            if name not in record_commands.COMMANDS and name not in (STEP, "publish"):
                raise NotImplementedError(f"the swarm's keys are in NATS, where {name} has no answer")
        answers = iter(self._stored([call for call in self.calls if call[0] != "publish"]))
        for name, args, kwargs in self.calls:
            if name == "publish":
                with contextlib.suppress(StoreError):
                    self.client.publish(*args, **kwargs)
        return [0 if call[0] == "publish" else next(answers) for call in self.calls]

    def _stored(self, calls: list[Call]) -> list[Any]:
        store, watched = self.client.store, self._watched if self._watched.read else None
        if watched is None and all(name in record_commands.READS for name, _, _ in calls):
            return store.read(calls, together=self.transaction) if calls else []
        if self.transaction or watched is not None:
            return store.transact(calls, watched)
        return store.apart(calls, _in_slices)


def _in_slices(store: RecordStore, calls: list[Call]) -> list[Any]:
    slices = [calls[start : start + SLICE] for start in range(0, len(calls), SLICE)]
    return [answer for part in slices for answer in _sliced(store, part)]


def _sliced(store: RecordStore, calls: list[Call]) -> list[Any]:
    """Commands with no transaction around them, in halves when together they change too many records for one step."""
    try:
        return store.transact(calls)
    except StoreRefused as error:
        if len(calls) == 1 or isinstance(error, NotPermitted):
            raise
        half = len(calls) // 2
        return _sliced(store, calls[:half]) + _sliced(store, calls[half:])


class Lock:
    """The part of a redis-py lock the swarm uses, on records."""

    def __init__(self, client: StoreClient, name: str, timeout: float | None, blocking_timeout: float | None) -> None:
        self.client, self.name, self.timeout, self.blocking_timeout = client, name, timeout, blocking_timeout
        self.token = ""

    def acquire(self) -> bool:
        token = secrets.token_hex(16)
        stop = None if self.blocking_timeout is None else time.monotonic() + self.blocking_timeout
        life_ms = None if self.timeout is None else int(self.timeout * 1000)
        while not self.client.set(self.name, token, nx=True, px=life_ms):
            if stop is not None and time.monotonic() + LOCK_PAUSE_S > stop:
                return False
            time.sleep(LOCK_PAUSE_S)
        self.token = token
        return True

    def release(self) -> None:
        def body(redis: Commands) -> bool:
            held = redis.get(self.name) == self.token
            if held:
                redis.delete(self.name)
            return held

        if not self.token:
            raise LockFailed("Cannot release a lock that's not owned or is already unlocked.")
        with tenure.write(gives_back=True):
            released = self.client.store.transact([(STEP, (body, (self.name,)), {})])[0]
        self.token = ""
        if not released:
            raise LockLost("Cannot release a lock that's no longer owned")

    def __enter__(self) -> "Lock":
        if not self.acquire():
            raise LockFailed("Unable to acquire lock within the time specified")
        return self

    def __exit__(self, *_: object) -> None:
        self.release()
