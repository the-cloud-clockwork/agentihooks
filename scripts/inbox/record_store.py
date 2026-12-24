"""Runs Redis commands on the records of one bucket: each step sees its own changes and stores all of them or none."""

import fnmatch
import json
import random
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from threading import Lock
from typing import Any, Protocol, cast

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError, ResponseError, WatchError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict, StateRefused
from scripts.events.record_names import HEADS, LOGIN_BUCKET, bucket_of
from scripts.inbox import record_commands
from scripts.inbox.record_layout import ENDS, KIND, Items, Parts, Table, View, head_of
from scripts.inbox.records import Record, RecordReader, Records, Step, TooLarge, key_of, parts_of

TRIES = 64
PAUSE_S = 0.002
LONGEST_PAUSE_S = 0.1
STEP = "step"
WILDCARD = re.compile(r"[*?\[]")
COPIES_BYTES = 32 * 1024 * 1024
KEPT_READS = ("lrange", "hgetall")

Call = tuple[str, tuple[Any, ...], dict[str, Any]]


@contextmanager
def as_redis() -> Generator[None, None, None]:
    """A bus failure raised as the Redis error the callers already handle."""
    from nats.errors import Error as BusError
    from nats.errors import TimeoutError as BusTimeout

    try:
        yield
    except StateRefused as error:
        raise NoPermissionError(str(error)) from error
    except BusTimeout as error:
        raise RedisTimeout(f"nats did not answer: {error}") from error
    except (BusError, RuntimeError, OSError) as error:
        raise RedisConnectionError(f"nats is unreachable: {error}") from error


class BucketRecords(RecordReader, Protocol):
    @property
    def logins(self) -> "BucketRecords": ...

    @property
    def bus(self) -> Any: ...


class Answering(Records):
    """Records whose bus failures are Redis errors. logins names the bucket of the login keys, when there is one beside."""

    def __init__(self, bus: Any, bucket: str, logins: str = "", run: Callable[[Any], Any] | None = None) -> None:
        super().__init__(bus, bucket, run)
        self.logins: Answering = Answering(bus, logins, run=run) if logins else self

    def of(self, key: str) -> "Answering":
        """The records that hold a key, these or the login ones beside them."""
        return self.logins if bucket_of(key) == LOGIN_BUCKET else self

    def provision(self, replicas: int = 1) -> None:
        super().provision(replicas)
        if self.logins is not self:
            self.logins.provision(replicas)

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


def keys_of(calls: Iterable[Call]) -> list[str]:
    """The keys calls name; a step names the ones it wants read together."""
    return [
        key
        for name, args, kwargs in calls
        for key in (args[1] if name == STEP else record_commands.keys_in(name, args, kwargs))
    ]


@dataclass(frozen=True)
class Copy:
    """The elements of a list as they were at one revision of its head, with the edition and the count of rewritten
    elements that head named."""

    revision: int
    size: int
    elements: dict[str, Any]
    edition: str = ""
    rewritten: int = 0


class Copies:
    """The split lists and hashes this process read whole, each good while its head keeps the revision it was read at.
    The one used longest ago goes first once they hold more than COPIES_BYTES."""

    def __init__(self) -> None:
        self._held: OrderedDict[str, Copy] = OrderedDict()
        self._size = 0
        self._lock = Lock()

    def lend(self, body: Items | Table, revision: int) -> bool:
        """Give body its elements when they were read at revision; whether they were. Of an older copy of a list of the
        same edition it gives the elements that were not rewritten since, and the others are left to be read."""
        parts = cast(Parts, body.parts)
        with self._lock:
            copy = self._held.get(parts.root)
            if copy is None or copy.revision > revision:
                return False
            if copy.revision < revision and (
                isinstance(body, Table) or not body.edition or copy.edition != body.edition
            ):
                return False
            self._held.move_to_end(parts.root)
        parts.held = {**copy.elements}
        parts.whole = copy.revision == revision
        if isinstance(body, Items) and not parts.whole:
            for name in body.rewritten[copy.rewritten :]:
                parts.held.pop(name, None)
        return parts.whole

    def keep(self, body: Items | Table, revision: int) -> None:
        """Keep the elements of body when it read them all."""
        parts = cast(Parts, body.parts)
        if isinstance(body, Table):
            if parts.whole:
                size = sum(len(name) + len(json.dumps(row)) for name, row in parts.held.items())
                self._put(parts.root, Copy(revision, size, {**parts.held}))
            return
        names = map(str, range(body.first, body.after))
        elements = {name: value for name in names if isinstance(value := parts.held.get(name), str)}
        if len(elements) == len(body):
            size = sum(len(value.encode()) for value in elements.values())
            self._put(parts.root, Copy(revision, size, elements, body.edition, len(body.rewritten)))

    def _put(self, root: str, copy: Copy) -> None:
        """Hold copy in place of an older one; one larger than all copies may be is not held and drops no other."""
        with self._lock:
            if replaced := self._held.pop(root, None):
                self._size -= replaced.size
            if copy.size > COPIES_BYTES:
                return
            self._size += copy.size
            self._held[root] = copy
            while self._size > COPIES_BYTES:
                self._size -= self._held.popitem(last=False)[1].size


class RecordStore:
    """The keys of one bucket. With bucket a step refuses every key that belongs in another one."""

    def __init__(self, records: RecordReader, bucket: str = "") -> None:
        self.records, self.bucket = records, bucket
        self._copies = Copies()

    def step(self) -> Step:
        return Step(self.records)

    def watch(self, step: Step, keys: Iterable[str]) -> None:
        step.prefetch(head_of(key) for key in keys)

    def _view(self, step: Step, calls: list[Call]) -> View:
        """What a step sees, with the heads of the keys and the members its calls name already read together."""
        self.watch(step, keys_of(calls))
        view = View(step, self.records.now_ms(), bucket=self.bucket)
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

    def _unlent(self, step: Step, view: View, calls: list[Call]) -> list[tuple[Items | Table, int]]:
        """The split lists and hashes calls read that no copy answers, each with the revision of its head."""
        unlent: list[tuple[Items | Table, int]] = []
        for name, args, kwargs in calls:
            if name not in KEPT_READS:
                continue
            body = view.entry(record_commands.keys_in(name, args, kwargs)[0]).body
            if isinstance(body, Items | Table) and body.parts is not None:
                revision = step.read[body.parts.head].revision
                if not self._copies.lend(body, revision):
                    unlent.append((body, revision))
        return unlent

    def _unmoved(self, lists: list[tuple[Items | Table, int]]) -> list[tuple[Items | Table, int]]:
        """The lists and hashes whose heads are still at the revision they were read at, so a read that runs again asks for the
        elements of the changed ones alone."""
        found = self.records.many([cast(Parts, body.parts).head for body, _ in lists]) if lists else {}
        return [(body, at) for body, at in lists if found[cast(Parts, body.parts).head].revision == at]

    def _keep(self, lists: list[tuple[Items | Table, int]]) -> None:
        for body, revision in lists:
            self._copies.keep(body, revision)

    def read(self, calls: list[Call], watched: Step | None = None, together: bool = False) -> list[Any]:
        """The answers to calls that only read. Values read in parts, the keys of a call that names several and every key
        of calls read together are read again when they changed meanwhile, and so is what a call failed on; a key that
        changed since watched raises WatchError."""
        together = together or any(len(record_commands.keys_in(*call)) > 1 for call in calls)
        for attempt in range(TRIES):
            step = self.step()
            if watched is not None:
                names = map(head_of, keys_of(calls))
                step.read.update({name: watched.read[name] for name in names if name in watched.read})
                step.moments = watched.moments
            try:
                view = self._view(step, calls)
                unlent = self._unlent(step, view, calls) if watched is None else []
                answers = self._apply(view, calls)
            except Exception:
                if not self._torn(step):
                    raise
            else:
                whole = not step.split and not (together and step.moments > 1) or not self._torn(step)
                self._keep(unlent if whole else self._unmoved(unlent))
                if whole:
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


def _lives(notes: Mapping[str, str], now: int) -> bool:
    ends = int(notes.get(ENDS) or 0)
    return not ends or ends > now
