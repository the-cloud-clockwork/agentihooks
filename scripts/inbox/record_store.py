"""Runs Redis commands on the records of one bucket: each step sees its own changes and stores all of them or none."""

import fnmatch
import json
import random
import re
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from functools import partial
from itertools import batched
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError, WatchError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict
from scripts.inbox import record_commands
from scripts.inbox.record_layout import ENDS, HEADS, KIND, PARTS, Parts, Table, View, head_of
from scripts.inbox.records import WRITTEN, Record, Records, Step, TooLarge, key_of, parts_of

SWEPT_AT_ONCE = 500
UNNAMED_MS = 15 * 60_000
TRIES = 64
PAUSE_S = 0.002
LONGEST_PAUSE_S = 0.1
STEP = "step"
WILDCARD = re.compile(r"[*?\[]")

Call = tuple[str, tuple[Any, ...], dict[str, Any]]


@contextmanager
def as_redis() -> Generator[None, None, None]:
    """A bus failure raised as the Redis error the callers already handle."""
    from nats.errors import Error as BusError
    from nats.errors import TimeoutError as BusTimeout

    try:
        yield
    except BusTimeout as error:
        raise RedisTimeout(f"nats did not answer: {error}") from error
    except (BusError, RuntimeError, OSError) as error:
        raise RedisConnectionError(f"nats is unreachable: {error}") from error


class Answering(Records):
    """Records whose bus failures are Redis errors."""

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        with as_redis():
            return super().at_once(keys)

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        with as_redis():
            return super().below(root, beside, revision)

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        with as_redis():
            return super().notes(root)

    def now_ms(self) -> int:
        with as_redis():
            return super().now_ms()

    def commit(self, step: Step) -> None:
        with as_redis():
            super().commit(step)


class Commands:
    """The Redis commands on one step: each sees the changes before it, and none is stored before the step ends."""

    def __init__(self, view: View, read: Callable[[list[Call]], list[Any]]) -> None:
        self._view, self._read = view, read

    def now_ms(self) -> int:
        """The server's clock, the same moment for the whole step."""
        return self._view.now

    def glance(self, keys: list[str]) -> list[str | None]:
        """The texts stored under keys, of one moment. The commit does not check them, so a writer that changes one
        meanwhile never makes the step run again; the step's own changes are not in them."""
        return self._read([("mget", (keys,), {})])[0] if keys else []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name not in record_commands.COMMANDS:
            raise AttributeError(name)
        return partial(record_commands.COMMANDS[name], self._view)


def _pause(attempt: int) -> None:
    time.sleep(random.uniform(0, min(PAUSE_S * 2**attempt, LONGEST_PAUSE_S)))


def _keys(calls: Iterable[Call]) -> list[str]:
    """The keys calls name; a step names the ones it wants read together."""
    return [
        key
        for name, args, kwargs in calls
        for key in (args[1] if name == STEP else record_commands.keys_in(name, args, kwargs))
    ]


class RecordStore:
    def __init__(self, records: Records) -> None:
        self.records = records

    def step(self) -> Step:
        return Step(self.records)

    def watch(self, step: Step, keys: Iterable[str]) -> None:
        step.prefetch(head_of(key) for key in keys)

    def _view(self, step: Step, calls: list[Call]) -> View:
        """What a step sees, with the heads of the keys and the members its calls name already read together."""
        self.watch(step, _keys(calls))
        view = View(step, self.records.now_ms())
        wanted: list[tuple[Parts, dict[str, str]]] = []
        for name, args, kwargs in calls:
            if members := record_commands.members_in(name, args, kwargs):
                body = view.entry(record_commands.keys_in(name, args, kwargs)[0]).body
                if isinstance(body, Table) and body.parts is not None:
                    wanted.append((body.parts, body.parts.missing(body.part_of(member) for member in members)))
        if names := [full for _, missing in wanted for full in missing]:
            found = step.parts([*dict.fromkeys(names)])
            for parts, missing in wanted:
                parts.take(missing, found)
        return view

    def _apply(self, view: View, calls: list[Call]) -> list[Any]:
        return [
            args[0](Commands(view, self.read))
            if name == STEP
            else record_commands.COMMANDS[name](view, *args, **kwargs)
            for name, args, kwargs in calls
        ]

    def read(self, calls: list[Call], watched: Step | None = None, together: bool = False) -> list[Any]:
        """The answers to calls that only read. Values read in parts, the keys of a call that names several and every key
        of calls read together are read again when they changed meanwhile, and so is what a call failed on; a key that
        changed since watched raises WatchError."""
        together = together or any(len(record_commands.keys_in(*call)) > 1 for call in calls)
        for attempt in range(TRIES):
            step = self.step()
            if watched is not None:
                names = map(head_of, _keys(calls))
                step.read.update({name: watched.read[name] for name in names if name in watched.read})
                step.moments = watched.moments
            try:
                answers = self._apply(self._view(step, calls), calls)
            except Exception:
                if not self._torn(step):
                    raise
            else:
                if not step.split and not (together and step.moments > 1) or not self._torn(step):
                    return answers
            self._still(watched)
            _pause(attempt)
        raise RedisConnectionError(f"the records kept changing over {TRIES} tries")

    def _torn(self, step: Step) -> bool:
        """Whether a record step read changed since, so what it saw may never have been true at one moment."""
        try:
            self.records.verify(step, list(step.read))
        except StateConflict:
            return True
        return False

    def transact(self, calls: list[Call], watched: Step | None = None) -> list[Any]:
        for attempt in range(TRIES):
            step = self.step()
            if watched is not None:
                step.read.update(watched.read)
            try:
                view = self._view(step, calls)
                answers = self._apply(view, calls)
                view.flush()
            except Exception:
                if not self._torn(step):
                    raise
                self._still(watched)
                _pause(attempt)
                continue
            try:
                self.records.commit(step)
                return answers
            except TooLarge as error:
                raise ResponseError(str(error)) from error
            except StateConflict:
                self._still(watched)
            _pause(attempt)
        raise RedisConnectionError(f"the records kept changing over {TRIES} tries")

    def _still(self, watched: Step | None) -> None:
        """Raise WatchError when a watched key is what changed."""
        if watched is None:
            return
        try:
            self.records.verify(watched, list(watched.read))
        except StateConflict:
            raise WatchError("Watched variable changed.") from None

    def scan(self, pattern: str = "*", kind: str | None = None) -> list[str]:
        """The keys that match a Redis glob pattern, of one type when kind names it."""
        head = WILDCARD.split(pattern, maxsplit=1)[0]
        if head == pattern:
            [found] = self.read([("type", (pattern,), {})])
            return [pattern] if found != "none" and kind in (None, found) else []
        root = ".".join((HEADS, *(key_of(part) for part in head.split(":")[:-1])))
        now, matches = self.records.now_ms(), re.compile(fnmatch.translate(pattern)).match
        found_keys: list[str] = []
        for name, notes in self.records.notes(root).items():
            key = ":".join(parts_of(name)[1:])
            if matches(key) and _lives(notes, now) and kind in (None, notes.get(KIND)):
                found_keys.append(key)
        return found_keys


def _left_over(name: str, head: dict[str, Any] | None, written_at: int, now: int) -> bool:
    """Whether no reader can reach the part called name: its key has no value of that generation, or its element left
    the list. A generation no head names is left alone for a while, because its step may not be stored yet."""
    _, generation, element = name.rsplit(".", 2)
    if head is None or head.get("g") != generation:
        return now - written_at > UNNAMED_MS
    return "a" in head and not head["a"] <= int(element) < head["z"]


def sweep(records: Records) -> int:
    """Drop the parts no head names any more; how many went. Each key goes in steps of its own that check its head, the
    first part of a generation before its others, because a step that is about to name them checks that one."""
    keys: dict[str, dict[str, int]] = {}
    for name, notes in records.notes(PARTS).items():
        owner = name.removeprefix(f"{PARTS}.").rsplit(".", 2)[0]
        keys.setdefault(owner, {})[name] = int(notes.get(WRITTEN) or 0)
    gone = 0
    for owner, parts in keys.items():
        for some in batched(sorted(parts.items()), SWEPT_AT_ONCE):
            gone += records.run(partial(_sweep_some, owner, some))
    return gone


def _sweep_some(owner: str, parts: tuple[tuple[str, int], ...], step: Step) -> int:
    raw, now = step.get(f"{HEADS}.{owner}"), step.records.now_ms()
    head: dict[str, Any] | None = json.loads(raw) if raw is not None else None
    stale = [name for name, written_at in parts if _left_over(name, head, written_at, now)]
    for name in stale:
        step.put_part(name, None, False)
    return len(stale)


def _lives(notes: Mapping[str, str], now: int) -> bool:
    ends = int(notes.get(ENDS) or 0)
    return not ends or ends > now
