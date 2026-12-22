"""A Redis client whose inbox and seat keys live in NATS records; every other key goes to the Redis client it wraps.

A pipeline keeps the meaning of WATCH, MULTI and EXEC: its commands are stored together or not at all, and a watched
key that changed raises WatchError. A command on a key that was not watched is run again on a fresh read, as Redis
would have run it after the other writer.
"""

import fnmatch
import itertools
import random
import re
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from nats.errors import Error as BusError
from nats.errors import TimeoutError as BusTimeout
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError, WatchError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict
from scripts.inbox import record_commands
from scripts.inbox.records import Records, Step, key_of, parts_of, token
from scripts.swarm.keyspace import ROOT

TRIES = 64
PAUSE_S = 0.002
LONGEST_PAUSE_S = 0.1
SLICE = 400
WAIT_S = 20.0
WILDCARD = re.compile(r"[*?\[]")
OWNED = re.compile(
    rf"{re.escape(ROOT)}:(?:hive:[^:]+:)?(?:inbox|seat|seat-of|seat-index|seat-legacy|seat-learned)(?::|$)"
)

Call = tuple[str, tuple[Any, ...], dict[str, Any]]


def owned(key: str) -> bool:
    return OWNED.match(key) is not None


def address(key: str) -> str:
    return key_of(*key.split(":"))


@contextmanager
def as_redis() -> Iterator[None]:
    """A bus failure raised as the Redis error the callers already handle."""
    try:
        yield
    except BusTimeout as error:
        raise RedisTimeout(f"nats did not answer: {error}") from error
    except (BusError, RuntimeError, OSError) as error:
        raise RedisConnectionError(f"nats is unreachable: {error}") from error


class _Peek:
    """Reads outside a transaction: a watched record as it was watched, any other as it is now."""

    def __init__(self, records: Records, watched: Step) -> None:
        self.records, self.watched = records, watched

    def get(self, key: str) -> bytes | None:
        found = self.watched.read.get(key)
        return (found or self.records.get(key)).value

    def put(self, key: str, value: bytes, life_s: int = 0) -> None:
        raise AssertionError("a read stores nothing")

    def drop(self, key: str) -> None:
        raise AssertionError("a read stores nothing")


class RecordStore:
    """The commands of record_commands run on one bucket."""

    def __init__(self, records: Records) -> None:
        self.records = records

    def watch(self, step: Step, keys: Iterable[str]) -> None:
        wanted = [name for name in dict.fromkeys(map(address, keys)) if name not in step.read]
        with as_redis():
            step.read.update(self.records.many(wanted))

    def peek(self, call: Call, watched: Step) -> Any:
        name, args, kwargs = call
        with as_redis():
            return _apply([call], _view(_Peek(self.records, watched)))[0]

    def read(self, calls: list[Call]) -> list[Any]:
        """The answers to calls that only read, each key read once and nothing checked."""
        step = Step(self.records)
        self.watch(step, _keys(calls))
        with as_redis():
            return _apply(calls, _view(step))

    def transact(self, calls: list[Call], watched: Step) -> list[Any]:
        for attempt in range(TRIES):
            step = Step(self.records, dict(watched.read))
            self.watch(step, _keys(calls))
            with as_redis():
                view = _view(step)
                answers = _apply(calls, view)
                try:
                    self.records.commit(step)
                except StateConflict:
                    self._still(watched)
                else:
                    self._tell(view.published)
                    return answers
            time.sleep(random.uniform(0, min(PAUSE_S * 2**attempt, LONGEST_PAUSE_S)))
        raise RedisConnectionError(f"the inbox records kept changing over {TRIES} tries")

    def _still(self, watched: Step) -> None:
        try:
            self.records.verify(watched, list(watched.read))
        except StateConflict:
            raise WatchError("Watched variable changed.") from None

    def _tell(self, published: list[tuple[str, str]]) -> None:
        for channel, message in published:
            self.records.tell(token(channel), message.encode())

    def scan(self, pattern: str) -> list[str]:
        head = WILDCARD.split(pattern, maxsplit=1)[0]
        if head == pattern:
            return [pattern] if self.read([("exists", (pattern,), {})])[0] else []
        with as_redis():
            found = self.records.under(*head.split(":")[:-1])
        now = record_commands.now_ms()
        held = [":".join(parts_of(name)) for name, entry in found.items() if record_commands.decode(entry.value, now)]
        return [key for key in held if fnmatch.fnmatchcase(key, pattern)]


def _view(source: Any) -> record_commands.View:
    return record_commands.View(source, address, record_commands.now_ms())


def _apply(calls: list[Call], view: record_commands.View) -> list[Any]:
    return [record_commands.COMMANDS[name](view, *args, **kwargs) for name, args, kwargs in calls]


def _keys(calls: list[Call]) -> list[str]:
    return [key for name, args, kwargs in calls for key in record_commands.keys_in(name, args, kwargs)]


class Doorbell:
    """A subscription to a channel the way redis-py's PubSub answers one."""

    def __init__(self, records: Records) -> None:
        self.records = records
        self.bells: list[Any] = []

    def subscribe(self, *channels: str) -> None:
        with as_redis():
            self.bells += [(channel, self.records.listen(token(channel))) for channel in channels]

    def get_message(self, ignore_subscribe_messages: bool = False, timeout: float | None = 0.0) -> dict | None:
        """The next message within timeout seconds, WAIT_S at most; None when none came."""
        wait_s = WAIT_S if timeout is None else min(max(timeout, 0.0), WAIT_S)
        with as_redis():
            for channel, bell in self.bells:
                if (data := self.records.heard(bell, wait_s / len(self.bells))) is not None:
                    return {"type": "message", "pattern": None, "channel": channel, "data": data.decode()}
        return None

    def close(self) -> None:
        bells, self.bells = self.bells, []
        with as_redis():
            for _, bell in bells:
                self.records.unlisten(bell)


class RoutedRedis:
    def __init__(self, redis: Any, records: Records) -> None:
        self.base = redis
        self.store = RecordStore(records)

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
        if name in record_commands.READS:
            return self.store.read([call])[0]
        return self.store.transact([call], Step(self.store.records))[0]

    def scan_iter(self, match: str = "*", count: int | None = None, **kwargs: Any) -> Iterator[str]:
        head = WILDCARD.split(match, maxsplit=1)[0]
        if owned(head):
            return iter(self.store.scan(match))
        rest = (key for key in self.base.scan_iter(match=match, count=count, **kwargs) if not owned(key))
        return itertools.chain(rest, self.store.scan(match)) if _may_own(head) else rest

    def zscan_iter(self, name: str, **kwargs: Any) -> Iterator[tuple[str, float]]:
        if not owned(name):
            return self.base.zscan_iter(name, **kwargs)
        return iter(self._one(("zrange", (name, 0, -1), {"withscores": True})))

    def pipeline(self, transaction: bool = True, shard_hint: Any = None) -> "RoutedPipeline":
        return RoutedPipeline(self, transaction)

    def pubsub(self, **kwargs: Any) -> Doorbell:
        return Doorbell(self.store.records)


def _may_own(head: str) -> bool:
    """Whether a pattern that starts with head can match a key of the inbox or of a seat."""
    root = f"{ROOT}:"
    return (
        root.startswith(head)
        or head.startswith(root)
        and any(
            name.startswith(head.removeprefix(root)) or head.removeprefix(root).startswith("hive:")
            for name in ("inbox:", "seat:", "seat-of:", "seat-index:", "seat-legacy:", "seat-learned:", "hive:")
        )
    )


def routed(call: Call) -> bool:
    """Whether the records answer call; one command never names keys of both stores."""
    name, args, kwargs = call
    if name == "publish":
        return owned(args[0])
    sides = {owned(key) for key in record_commands.keys_in(name, args, kwargs)}
    if len(sides) > 1:
        raise ValueError(f"{name} names keys of the inbox records and of Redis in one command")
    return sides == {True}


class RoutedPipeline:
    def __init__(self, client: RoutedRedis, transaction: bool) -> None:
        self.client, self.transaction = client, transaction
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
        if getattr(self, "guard", None) is not None:
            self.guard.reset()
        self.watched = Step(self.client.store.records)
        self.guard: Any = None
        self.watching = self.explicit = False
        self.calls: list[Call] = []

    def watch(self, *names: str) -> bool:
        if self.explicit:
            raise RedisError("Cannot issue a WATCH after a MULTI")
        self.watching = True
        mine = [name for name in names if owned(name)]
        self.client.store.watch(self.watched, mine)
        if rest := [name for name in names if not owned(name)]:
            self.guard = self.guard or self.client.base.pipeline()
            self.guard.watch(*rest)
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
        if call[0] in record_commands.READS and call[0] != "ping" and routed(call):
            return self.client.store.peek(call, self.watched)
        return getattr(self.client, call[0])(*call[1], **call[2])

    def execute(self, raise_on_error: bool = True) -> list[Any]:
        try:
            if not self.calls and not self.watching:
                return []
            return self._execute()
        finally:
            self.reset()

    def _execute(self) -> list[Any]:
        """Run the Redis commands beside the records. The two stores share no transaction: watched Redis keys are
        checked, with their writes, before the records are stored; with none watched the records go first."""
        sides = [self._mine(call) for call in self.calls]
        mine = [call for call, side in zip(self.calls, sides) if side]
        rest = [call for call, side in zip(self.calls, sides) if not side]
        if self.guard is not None:
            others = self._on_redis(rest)
            answers = self._on_records(mine)
        else:
            answers = self._on_records(mine)
            others = self._on_redis(rest)
        found = {True: iter(answers), False: iter(others)}
        return [next(found[side]) for side in sides]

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

    def _on_records(self, calls: list[Call]) -> list[Any]:
        store = self.client.store
        if self.transaction:
            return store.transact(calls, self.watched) if calls or self.watched.read else []
        if all(name in record_commands.READS for name, _, _ in calls):
            return store.read(calls)
        return [
            answer
            for start in range(0, len(calls), SLICE)
            for answer in store.transact(calls[start : start + SLICE], Step(store.records))
        ]

    def _mine(self, call: Call) -> bool:
        if call[0] == "ping":
            return self.guard is None
        return call[0] in record_commands.COMMANDS and routed(call)
