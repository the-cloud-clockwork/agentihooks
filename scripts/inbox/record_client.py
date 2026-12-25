"""One client for every key the swarm keeps in Redis, which answers from Redis or from NATS records.

scripts.events.config.on_records says whether a process follows the gate, one record in NATS that says where the keys
live; one that does not gets the plain redis-py client, with nothing here in the way. All keys live on one side, so no
transaction is ever split. A gate that says held makes every command wait while the keys move.
"""

import contextlib
import fnmatch
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import replace
from functools import cached_property, partial
from importlib import import_module
from typing import Any

from scripts.events.record_names import BUCKET, LOGIN_BUCKET
from scripts.inbox import record_bell, record_commands
from scripts.inbox.record_buckets import Stores
from scripts.inbox.record_step import Script
from scripts.inbox.record_step import step as step
from scripts.inbox.record_store import STEP, Answering, BucketRecords, Call, Commands, RecordStore, as_redis, joined
from scripts.inbox.records import GATE, Moment, Step
from scripts.storage.errors import (
    Changed,
    LockFailed,
    LockLost,
    NotPermitted,
    StoreError,
    StoreGone,
    StoreRefused,
    StoreSilent,
)

ON_REDIS, HELD, ON_RECORDS = "redis", "held", "records"
MEMO_S = 1.0
TRUSTED_S = 30.0
HELD_S = 300.0
HELD_PAUSE_S = 0.25
LOCK_PAUSE_S = 0.1
WAIT_S = 1.0
SLICE = 400
SERVER = frozenset("connection_pool close get_connection_kwargs set_retry".split())
GONE_S = 60.0
NO_SERVER: dict[str, Any] = {
    "acl_setuser": True, "acl_deluser": None, "acl_save": None, "acl_whoami": "", "acl_getuser": None, "config_get": {},
}  # fmt: skip


def side_of(gate: bytes | None) -> str:
    """The side a gate record names; a held one goes on with the side the keys were on and who holds it."""
    return gate.decode().split()[0] if gate else ON_REDIS


def open_records() -> Answering:
    """The store's two buckets, over the one connection this process keeps to its root bus."""
    from scripts.events.config import NO_NATS, BusConfig, creates_store, store_environ

    environ = store_environ()
    config = BusConfig.from_environ(environ)
    if config.backend != "nats":
        raise StoreGone(NO_NATS)
    state: Any = import_module("scripts.events.state")
    records = Answering(state._root(replace(config, scoped=False)), BUCKET, LOGIN_BUCKET)
    if creates_store(environ):
        _create(records, config.replicas)
    return records


def _create(records: Answering, replicas: int) -> None:
    """Make the buckets of a store nobody set up and open its gate; a gate that says anything is left as it is."""
    try:
        if records.get(GATE).value is not None:
            return
    except StoreGone:
        pass
    records.provision(replicas)
    records.run(_opened)


def _opened(step: Step) -> None:
    if step.get(GATE) is None:
        step.put(GATE, ON_RECORDS.encode())


class StoreClient:
    needs_redis = False

    def __init__(self, redis: Any, records: Callable[[], BucketRecords], held_s: float | None = None) -> None:
        self.base = redis
        self._held_s = held_s
        self._records = records
        self._side, self._read_at = "", Moment()
        self._gone_at = Moment()

    @cached_property
    def store(self) -> Stores:
        with as_redis():
            return Stores(self._records())

    def _gate(self) -> str:
        """Where the keys live. An answer is used for MEMO_S; one that cannot be read again is trusted for TRUSTED_S,
        and a move waits longer than that before it copies. A host that slept meanwhile trusts neither."""
        if self._side and self._read_at.within(MEMO_S):
            return self._side
        asked = Moment.now()
        try:
            side = side_of(self.store.records.get(GATE).value)
        except StoreError:
            if self._side and self._read_at.within(TRUSTED_S):
                return self._side
            raise
        self._side, self._read_at = ("" if side == HELD else side), asked
        return side

    def on_records(self) -> bool:
        stop = time.monotonic() + (HELD_S if self._held_s is None else self._held_s)
        while (side := self._gate()) == HELD:
            if time.monotonic() > stop:
                raise StoreGone("the swarm's keys are moving between Redis and NATS; try again")
            time.sleep(HELD_PAUSE_S)
        return side == ON_RECORDS

    def answers(self) -> bool | None:
        """Whether NATS answers for the keys now, whatever was read before; None while Redis holds them."""
        return True if side_of(self.store.records.get(GATE).value) == ON_RECORDS else None

    def cuts(self) -> int:
        """How often the connection to NATS was lost."""
        return record_bell.cuts(self.store.records.bus)

    def forget(self) -> None:
        """Drop what was kept of earlier reads of the records."""
        self.store.forget()

    def _on_the_server(self, name: str) -> Callable[..., Any]:
        """A command on Redis itself while the keys are in NATS. A Redis that is gone has no users and no settings, and
        is asked again after GONE_S. One that answers with a refusal, a wrong login, loading or full, is not gone."""

        def command(*args: Any, **kwargs: Any) -> Any:
            if self._gone_at.within(GONE_S):
                return NO_SERVER[name]
            try:
                return getattr(self.base, name)(*args, **kwargs)
            except (StoreGone, StoreSilent) as error:
                from scripts.storage.redis_backend import gone

                if not gone(error) or getattr(error, "status_code", None):
                    raise
                self._gone_at = Moment.now()
                return NO_SERVER[name]

        return command

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in SERVER or not self.on_records():
            return getattr(self.base, name)
        if name in NO_SERVER:
            return getattr(self.base, name) if self.needs_redis else self._on_the_server(name)
        if name not in record_commands.COMMANDS:
            raise NotImplementedError(f"the swarm's keys are in NATS, where {name} has no answer")

        def command(*args: Any, **kwargs: Any) -> Any:
            return self._one((name, args, kwargs))

        return command

    def _one(self, call: Call) -> Any:
        return (self.store.read if call[0] in record_commands.READS else self.store.transact)([call])[0]

    def run_step(self, body: Callable[[Commands], Any], script: Script) -> Any:
        if self.on_records():
            return self._one((STEP, (body, script.keys, script), {}))
        return _issue(self.base, (STEP, (body, script.keys, script), {}))

    def run_as_one[T](self, body: Callable[[], T], keys: Iterable[str], checked: bool) -> T:
        return self.store.as_one(body, keys, checked) if self.on_records() else body()

    def register_script(self, script: str | bytes) -> "Registered":
        return Registered(self, script)

    def keys(self, pattern: str = "*") -> list[str]:
        return self.store.scan(pattern) if self.on_records() else self.base.keys(pattern)

    def scan_iter(self, match: str | None = None, count: int | None = None, _type: str | None = None) -> Iterator[str]:
        if not self.on_records():
            return self.base.scan_iter(match=match, count=count, _type=_type)
        return iter(self.store.scan(match or "*", _type))

    def scan(
        self, cursor: int = 0, match: str | None = None, count: int | None = None, _type: str | None = None
    ) -> tuple[int, list[str]]:
        """On records one page holds everything, so the cursor is at its end after it."""
        if not self.on_records():
            return self.base.scan(cursor=cursor, match=match, count=count, _type=_type)
        return 0, self.store.scan(match or "*", _type)

    def hscan(self, name: str, cursor: int = 0, match: str | None = None, count: int | None = None) -> Any:
        if not self.on_records():
            return self.base.hscan(name, cursor, match=match, count=count)
        found: dict[str, str] = self._one(("hgetall", (name,), {}))
        return 0, {field: value for field, value in found.items() if _matches(field, match)}

    def hscan_iter(self, name: str, match: str | None = None, count: int | None = None) -> Iterator[tuple[str, str]]:
        if not self.on_records():
            return self.base.hscan_iter(name, match=match, count=count)
        found: dict[str, str] = self.hscan(name, match=match)[1]
        return iter(found.items())

    def zscan_iter(self, name: str, match: str | None = None, count: int | None = None) -> Iterator[tuple[str, float]]:
        if not self.on_records():
            return self.base.zscan_iter(name, match=match, count=count)
        rows: list[tuple[str, float]] = self._one(("zrange", (name, 0, -1), {"withscores": True}))
        return (row for row in rows if _matches(row[0], match))

    def publish(self, channel: str, message: Any) -> int:
        if not self.on_records():
            return self.base.publish(channel, message)
        if (held := joined()) is not None:
            held.after.append(partial(record_bell.publish, self.store.records.bus, channel, message))
            return 0
        record_bell.publish(self.store.records.bus, channel, message)
        return 0

    def pubsub(self, **options: Any) -> Any:
        if self.on_records():
            return Listener(self, ON_RECORDS, record_bell.Bell(self.store.records.bus))
        return Listener(self, ON_REDIS, self.base.pubsub(**options))

    def moved_from(self, side: str) -> bool:
        return self._gate() not in (side, HELD)

    def lock(self, name: str, timeout: float | None = None, blocking_timeout: float | None = None) -> Any:
        if not self.on_records():
            return self.base.lock(name, timeout=timeout, blocking_timeout=blocking_timeout)
        return Lock(self, name, timeout, blocking_timeout)

    def pipeline(self, transaction: bool = True, shard_hint: Any = None) -> "StorePipeline":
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
    """A subscription on the side it was made on. Once the keys are on the other side it fails as a cut connection does,
    so whoever listens subscribes again."""

    def __init__(self, client: StoreClient, side: str, held: Any) -> None:
        self._client, self._side, self._held = client, side, held

    def __enter__(self) -> "Listener":
        return self

    def __exit__(self, *raised: object) -> None:
        self._held.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._held, name)

    def get_message(self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0) -> Any:
        """The next message. A long wait goes in turns of WAIT_S, so it ends soon after a cut or a move too."""
        stop = float("inf") if timeout is None else time.monotonic() + timeout
        while True:
            if self._client.moved_from(self._side):
                raise StoreGone("the swarm's keys moved between Redis and NATS; subscribe again")
            wait_s = max(0.0, min(WAIT_S, stop - time.monotonic()))
            found = self._held.get_message(ignore_subscribe_messages=ignore_subscribe_messages, timeout=wait_s)
            if found is not None or time.monotonic() >= stop:
                return found

    def listen(self) -> Iterator[dict[str, Any]]:
        while self._held.subscribed:
            if (found := self.get_message(timeout=1.0)) is not None:
                yield found


class Registered:
    """A script a caller keeps: it runs where the keys are when it is called, not where they were when it was made."""

    def __init__(self, client: StoreClient, text: str | bytes) -> None:
        self.client, self.text = client, text

    def __call__(self, keys: Sequence[str] = (), args: Sequence[Any] = (), client: Any = None) -> Any:
        return (self.client if client is None else client).eval(self.text, len(keys), *keys, *args)


def _matches(name: str, pattern: str | None) -> bool:
    return pattern is None or fnmatch.fnmatchcase(name, pattern)


class StorePipeline:
    """A redis-py pipeline on the side its client is on when it first watches or executes."""

    def __init__(self, client: StoreClient, transaction: bool) -> None:
        self.client, self.transaction = client, transaction
        self._pipe: Any = None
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
        pipe, self._pipe, self._watched = self._pipe, None, None
        self.explicit, self.calls = False, []
        if pipe is not None:
            pipe.reset()

    @property
    def _started(self) -> bool:
        return self._watched is not None or self._pipe is not None

    def _start(self) -> bool:
        """Choose the side once; whether it is records."""
        if not self._started:
            if self.client.on_records():
                self._watched = self.client.store.step()
            else:
                self._pipe = self.client.base.pipeline(transaction=self.transaction)
        return self._watched is not None

    def watch(self, *names: str) -> bool:
        if self.explicit:
            raise StoreError("Cannot issue a WATCH after a MULTI")
        if not self._start():
            return self._pipe.watch(*names)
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

    def run_step(self, body: Callable[[Commands], Any], script: Script) -> Any:
        return self._add((STEP, (body, script.keys, script), {}))

    def _add(self, call: Call) -> Any:
        """A command between WATCH and MULTI answers at once; any other waits for execute."""
        if not self._started or self.explicit:
            self.calls.append(call)
            return self
        if self._pipe is not None:
            return _issue(self._pipe, call)
        if call[0] in record_commands.READS:
            return self.client.store.read([call], self._watched)[0]
        if call[0] == STEP or call[0] in record_commands.COMMANDS:
            return self.client.store.transact([call])[0]
        return getattr(self.client, call[0])(*call[1], **call[2])

    def execute(self, raise_on_error: bool = True) -> list[Any]:
        try:
            if not self.calls and not self._started:
                return []
            return self._on_records() if self._start() else self._on_redis(raise_on_error)
        finally:
            self.reset()

    def _on_redis(self, raise_on_error: bool) -> list[Any]:
        if self.explicit:
            self._pipe.multi()
        for call in self.calls:
            _issue(self._pipe, call)
        return self._pipe.execute(raise_on_error=raise_on_error)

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


def _issue(redis: Any, call: Call) -> Any:
    name, args, kwargs = call
    if name != STEP:
        return getattr(redis, name)(*args, **kwargs)
    script: Script = args[2]
    return redis.eval(script.text, len(script.keys), *script.keys, *script.args)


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
