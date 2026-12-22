"""A Redis client that keeps the inbox and seat keys where the switch says: in Redis, or in NATS records.

The switch is a value both stores hold and every write checks in its own transaction, so no process writes to the store
the inbox left, whatever it was told when it started. Every other key goes to the Redis client this one wraps.

A pipeline keeps the meaning of WATCH, MULTI and EXEC on records: its commands are stored together or not at all, and a
watched key that changed raises WatchError. A command on a key that was not watched is run again on a fresh read, as
Redis would have run it after the other writer.
"""

import contextlib
import fnmatch
import itertools
import random
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import cached_property
from importlib import import_module
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, WatchError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict
from scripts.inbox import record_commands
from scripts.swarm.keyspace import ROOT

BUCKET = "inbox-records"
SWITCH = f"{ROOT}:inbox-store"
GATE = "_gate"
ON_REDIS, HELD, ON_RECORDS = "redis", "held", "nats"
BELL, MINE, REST = "bell", "mine", "rest"
MEMO_S = 1.0
HELD_S = 30.0
HELD_PAUSE_S = 0.25
TRIES = 64
PAUSE_S = 0.002
LONGEST_PAUSE_S = 0.1
SLICE = 400
WILDCARD = re.compile(r"[*?\[]")
FAMILIES = ("inbox", "seat", "seat-of", "seat-index", "seat-legacy", "seat-learned")
OWNED = re.compile(rf"{re.escape(ROOT)}:(?:hive:[^:]+:inbox|{'|'.join(FAMILIES)})(?::|$)")

Call = tuple[str, tuple[Any, ...], dict[str, Any]]


class Moved(Exception):
    """The inbox left the store a transaction was about to use."""


def owned(key: str) -> bool:
    return OWNED.match(key) is not None


def address(key: str) -> str:
    from scripts.inbox.records import key_of

    return key_of(*key.split(":"))


@contextmanager
def as_redis() -> Iterator[None]:
    """A bus failure raised as the Redis error the callers already handle."""
    from nats.errors import Error as BusError
    from nats.errors import TimeoutError as BusTimeout

    try:
        yield
    except BusTimeout as error:
        raise RedisTimeout(f"nats did not answer: {error}") from error
    except (BusError, RuntimeError, OSError) as error:
        raise RedisConnectionError(f"nats is unreachable: {error}") from error


class _Peek:
    """Reads outside a transaction: a watched record as it was watched, any other as it is now."""

    def __init__(self, records: Any, watched: Any) -> None:
        self.records, self.watched = records, watched

    def get(self, key: str) -> bytes | None:
        return (self.watched.read.get(key) or self.records.get(key)).value

    def put(self, key: str, value: bytes, life_s: int = 0) -> None:
        raise AssertionError("a read stores nothing")

    def drop(self, key: str) -> None:
        raise AssertionError("a read stores nothing")


class RecordStore:
    """The commands of record_commands run on one bucket, each transaction only while its gate is open."""

    def __init__(self, records: Any) -> None:
        self.records = records

    def step(self) -> Any:
        from scripts.inbox.records import Step

        return Step(self.records)

    def watch(self, step: Any, keys: Iterable[str]) -> None:
        wanted = [name for name in dict.fromkeys([GATE, *map(address, keys)]) if name not in step.read]
        with as_redis():
            step.read.update(self.records.many(wanted))
        if step.read[GATE].value != ON_RECORDS.encode():
            raise Moved

    def peek(self, call: Call, watched: Any) -> Any:
        with as_redis():
            return _apply([call], _Peek(self.records, watched))[0]

    def read(self, calls: list[Call]) -> list[Any]:
        """The answers to calls that only read, each key read once and nothing checked."""
        step = self.step()
        self.watch(step, _keys(calls))
        with as_redis():
            return _apply(calls, step)

    def transact(self, calls: list[Call], watched: Any) -> list[Any]:
        for attempt in range(TRIES):
            step = self.step()
            step.read.update(watched.read)
            self.watch(step, _keys(calls))
            with as_redis():
                answers = _apply(calls, step)
                try:
                    self.records.commit(step)
                    return answers
                except StateConflict:
                    self._still(watched)
            time.sleep(random.uniform(0, min(PAUSE_S * 2**attempt, LONGEST_PAUSE_S)))
        raise RedisConnectionError(f"the inbox records kept changing over {TRIES} tries")

    def _still(self, watched: Any) -> None:
        try:
            self.records.verify(watched, list(watched.read))
        except StateConflict:
            raise WatchError("Watched variable changed.") from None

    def dump(
        self, keys: list[str], sets: dict[str, list[str]]
    ) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        """Every key's type, value and time to live, and which candidates each set holds, none changed meanwhile."""
        for _ in range(TRIES):
            step = self.step()
            self.watch(step, [*keys, *sets])
            view = record_commands.View(step, address, record_commands.now_ms())
            held = {key: kept for key in keys if (kept := view.held(key)) is not None}
            members = {key: [name for name in names if name in _held_set(view, key)] for key, names in sets.items()}
            with as_redis(), contextlib.suppress(StateConflict):
                self.records.verify(step, list(step.read))
                dumped = {
                    key: {
                        "type": kept.kind,
                        "value": [*kept.value.items()] if kept.kind == record_commands.ZSET else kept.value,
                        "ttl_ms": max(kept.ends - view.now, 0),
                    }
                    for key, kept in held.items()
                }
                return dumped, {key: found for key, found in members.items() if found}
        raise RedisConnectionError(f"the inbox records kept changing over {TRIES} tries")

    def scan(self, pattern: str) -> list[str]:
        from scripts.inbox.records import parts_of

        head = WILDCARD.split(pattern, maxsplit=1)[0]
        if head == pattern:
            return [pattern] if self.read([("exists", (pattern,), {})])[0] else []
        with as_redis():
            named = {name: ":".join(parts_of(name)) for name in self.records.names(*head.split(":")[:-1])}
            matched = [name for name, key in named.items() if fnmatch.fnmatchcase(key, pattern)]
            found = self.records.many(matched)
        now = record_commands.now_ms()
        return [named[name] for name in matched if record_commands.decode(found[name].value, now)]


def _held_set(view: record_commands.View, key: str) -> set[str]:
    return record_commands.smembers(view, key)


def _apply(calls: list[Call], source: Any) -> list[Any]:
    view = record_commands.View(source, address, record_commands.now_ms())
    return [record_commands.COMMANDS[name](view, *args, **kwargs) for name, args, kwargs in calls]


def _keys(calls: list[Call]) -> list[str]:
    return [key for name, args, kwargs in calls for key in record_commands.keys_in(name, args, kwargs)]


def routed(call: Call) -> bool:
    """Whether call names an inbox or seat key; one command never names keys of both kinds."""
    name, args, kwargs = call
    if name not in record_commands.COMMANDS:
        return False
    sides = {owned(key) for key in record_commands.keys_in(name, args, kwargs)}
    if len(sides) > 1:
        raise ValueError(f"{name} names inbox keys and other keys in one command")
    return sides == {True}


def writes(call: Call) -> bool:
    return routed(call) and call[0] not in record_commands.READS


class RoutedRedis:
    def __init__(self, redis: Any, opened: Callable[[], Any]) -> None:
        """opened gives the Records of the inbox; it is called the first time the inbox is used in NATS."""
        self.base = redis
        self._opened = opened
        self._memo = ("", 0.0)

    @cached_property
    def store(self) -> RecordStore:
        with as_redis():
            return RecordStore(self._opened())

    def on_records(self, fresh: bool = False) -> bool:
        """Whether the inbox is in NATS now, waiting HELD_S while it moves."""
        stop = time.monotonic() + HELD_S
        while True:
            where, read_at = self._memo
            if fresh or not where or time.monotonic() - read_at > MEMO_S:
                where = self.base.get(SWITCH) or ON_REDIS
                self._memo = ("" if where == HELD else where, time.monotonic())
            if where != HELD:
                return where == ON_RECORDS
            if time.monotonic() > stop:
                raise RedisConnectionError("the inbox is moving between Redis and NATS; try again")
            time.sleep(HELD_PAUSE_S)

    def rerouted[T](self, act: Callable[[bool], T]) -> T:
        """act(on_records), again with a fresh reading while the inbox moved under it."""
        for attempt in range(TRIES):
            try:
                return act(self.on_records(fresh=attempt > 0))
            except Moved:
                time.sleep(PAUSE_S)
        raise RedisConnectionError("the inbox kept moving between Redis and NATS")

    def __getattr__(self, name: str) -> Any:
        if name not in record_commands.COMMANDS:
            return getattr(self.base, name)

        def command(*args: Any, **kwargs: Any) -> Any:
            return self._one((name, args, kwargs))

        return command

    def _one(self, call: Call) -> Any:
        name, args, kwargs = call
        if not routed(call):
            return getattr(self.base, name)(*args, **kwargs)
        if writes(call):
            with self.pipeline() as pipe:
                getattr(pipe, name)(*args, **kwargs)
                return pipe.execute()[0]

        def read(on_records: bool) -> Any:
            return self.store.read([call])[0] if on_records else getattr(self.base, name)(*args, **kwargs)

        return self.rerouted(read)

    def scan_iter(self, match: str = "*", count: int | None = None, **kwargs: Any) -> Iterator[str]:
        head = WILDCARD.split(match, maxsplit=1)[0]
        if not _may_own(head) or not self.on_records():
            return self.base.scan_iter(match=match, count=count, **kwargs)
        rest = (key for key in self.base.scan_iter(match=match, count=count, **kwargs) if not owned(key))
        return itertools.chain(() if owned(head) else rest, self.store.scan(match))

    def zscan_iter(self, name: str, **kwargs: Any) -> Iterator[tuple[str, float]]:
        if not owned(name):
            return self.base.zscan_iter(name, **kwargs)
        return iter(self._one(("zrange", (name, 0, -1), {"withscores": True})))

    def pipeline(self, transaction: bool = True, shard_hint: Any = None) -> "RoutedPipeline":
        return RoutedPipeline(self, transaction)

    def transaction(self, func: Callable[[Any], Any], *watches: str, **kwargs: Any) -> Any:
        """func run on a pipeline that watches watches, again while one of them changed, as redis-py does."""
        while True:
            with self.pipeline() as pipe:
                try:
                    if watches:
                        pipe.watch(*watches)
                    value = func(pipe)
                    answers = pipe.execute()
                    return value if kwargs.get("value_from_callable") else answers
                except WatchError:
                    if delay := kwargs.get("watch_delay"):
                        time.sleep(delay)


def routed_client(redis: Any) -> Any:
    """The client the inbox and the seats use over redis; one client keeps one, and what is routed already stays."""
    if redis is None or isinstance(redis, (RoutedRedis, RoutedPipeline)):
        return redis
    kept: dict[str, Any] = getattr(redis, "__dict__", {})
    if "_inbox_client" not in kept:
        kept["_inbox_client"] = RoutedRedis(redis, open_records)
    return kept["_inbox_client"]


def plain_client(redis: Any) -> Any:
    """The Redis client under a routed one, for the keys that stay on Redis."""
    return redis.base if isinstance(redis, RoutedRedis) else redis


def open_records() -> Any:
    """The inbox's bucket, over the one connection this process keeps to its root bus."""
    from scripts.events.config import BusConfig
    from scripts.inbox.records import Records

    config = BusConfig.from_environ()
    if config.backend != "nats":
        raise RedisConnectionError("the inbox is in NATS and this process has no NATS settings")
    state: Any = import_module("scripts.events.state")
    return Records(state._root(replace(config, scoped=False)), BUCKET)


def _may_own(head: str) -> bool:
    """Whether a pattern that starts with head can match an inbox or seat key."""
    root = f"{ROOT}:"
    if not head.startswith(root):
        return root.startswith(head)
    rest = head.removeprefix(root)
    return any(f"{name}:".startswith(rest) or rest.startswith(f"{name}:") for name in (*FAMILIES, "hive"))


class RoutedPipeline:
    """The store of its inbox keys is chosen once: by the first one it watches, else when it executes."""

    def __init__(self, client: RoutedRedis, transaction: bool) -> None:
        self.client, self.transaction = client, transaction
        self.guard: Any = None
        self.reset()

    def __enter__(self) -> "RoutedPipeline":
        return self

    def __exit__(self, *_: object) -> None:
        self.reset()

    def __len__(self) -> int:
        return len(self.calls)

    def __bool__(self) -> bool:
        return True

    def reset(self) -> None:
        self._unguard()
        self.side = ""
        self.watched: Any = None
        self.watching = self.explicit = False
        self.calls: list[Call] = []

    def _unguard(self) -> None:
        if self.guard is not None:
            self.guard.reset()
        self.guard = None

    def _guard(self, *names: str) -> None:
        if self.guard is None:
            self.guard = self.client.base.pipeline()
        self.guard.watch(*names)

    def _guard_switch(self) -> None:
        """Keep the inbox on Redis until this pipeline is done, or raise Moved when it is not there."""
        self._guard(SWITCH)
        if (self.guard.get(SWITCH) or ON_REDIS) != ON_REDIS:
            raise Moved

    def _choose(self, on_records: bool) -> None:
        if on_records:
            watched = self.client.store.step()
            self.client.store.watch(watched, [])
            self.watched = watched
        else:
            self._guard_switch()
        self.side = ON_RECORDS if on_records else ON_REDIS

    def watch(self, *names: str) -> bool:
        if self.explicit:
            raise RedisError("Cannot issue a WATCH after a MULTI")
        self.watching = True
        if not self.side and any(map(owned, names)):
            self.client.rerouted(self._choose)
        mine = [name for name in names if self.side == ON_RECORDS and owned(name)]
        if mine:
            self.client.store.watch(self.watched, mine)
        if rest := [name for name in names if name not in mine]:
            self._guard(*rest)
        return True

    def unwatch(self) -> bool:
        self.reset()
        return True

    def multi(self) -> None:
        if self.explicit:
            raise RedisError("Cannot issue nested calls to MULTI")
        if self.calls:
            raise RedisError("Commands without an initial WATCH have already been issued")
        self.explicit = True

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_"):
            raise AttributeError(name)

        def command(*args: Any, **kwargs: Any) -> Any:
            return self._add((name, args, kwargs))

        return command

    def _add(self, call: Call) -> Any:
        if not self.watching or self.explicit:
            self.calls.append(call)
            return self
        if self.watched is not None and routed(call) and not writes(call):
            return self.client.store.peek(call, self.watched)
        return getattr(self.client, call[0])(*call[1], **call[2])

    def execute(self, raise_on_error: bool = True) -> list[Any]:
        try:
            if not self.calls and not self.watching:
                return []
            return self._watched_run() if self.watching else self.client.rerouted(self._run)
        finally:
            self.reset()

    def _watched_run(self) -> list[Any]:
        """A pipeline that watched something runs once: when the inbox moved meanwhile its caller starts over."""
        try:
            if not self.side and any(map(routed, self.calls)):
                self._choose(self.client.on_records(fresh=True))
            return self._on_records() if self.side == ON_RECORDS else self._on_redis(self.calls)
        except Moved:
            raise WatchError("Watched variable changed.") from None

    def _run(self, on_records: bool) -> list[Any]:
        if on_records and any(map(routed, self.calls)):
            return self._on_records()
        if not any(map(writes, self.calls)):
            return self._on_redis(self.calls)
        try:
            self._guard_switch()
            return self._on_redis(self.calls)
        except WatchError:
            raise Moved from None
        finally:
            self._unguard()

    def _on_records(self) -> list[Any]:
        """Redis and the records share no transaction. A step that watched Redis keys has them checked, with its Redis
        writes, before its records are stored; with none watched the records go first. A bell rings last."""
        kinds = [self._kind(call) for call in self.calls]
        calls = {kind: [call for call, its in zip(self.calls, kinds) if its == kind] for kind in (MINE, REST, BELL)}
        if self.guard is not None:
            others = self._on_redis(calls[REST])
            answers = self._store(calls[MINE])
        else:
            answers = self._store(calls[MINE])
            others = self._on_redis(calls[REST])
        found = {MINE: iter(answers), REST: iter(others), BELL: itertools.repeat(0)}
        with contextlib.suppress(RedisError):
            for _, args, kwargs in calls[BELL]:
                self.client.base.publish(*args, **kwargs)
        return [next(found[kind]) for kind in kinds]

    def _kind(self, call: Call) -> str:
        if call[0] == "publish":
            return BELL
        return MINE if routed(call) or (call[0] == "ping" and self.guard is None) else REST

    def _on_redis(self, calls: list[Call]) -> list[Any]:
        if self.guard is None and not calls:
            return []
        pipe = self.guard or self.client.base.pipeline(transaction=self.transaction)
        if self.guard is not None:
            pipe.multi()
            if not calls:
                pipe.ping()
        for name, args, kwargs in calls:
            getattr(pipe, name)(*args, **kwargs)
        answers: list[Any] = pipe.execute()
        return answers if calls else []

    def _store(self, calls: list[Call]) -> list[Any]:
        store = self.client.store
        if self.transaction:
            return store.transact(calls, self.watched or store.step()) if calls or self.watched else []
        if not any(map(writes, calls)):
            return store.read(calls)
        return [
            answer
            for start in range(0, len(calls), SLICE)
            for answer in store.transact(calls[start : start + SLICE], store.step())
        ]
