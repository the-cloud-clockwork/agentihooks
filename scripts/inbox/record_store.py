"""Runs Redis commands on the records of one bucket: each step sees its own changes and stores all of them or none."""

import fnmatch
import json
import random
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import partial
from threading import Lock, get_ident
from typing import Any, Protocol, cast

from scripts.events.bus import CallRanOut, StateConflict, StateRefused
from scripts.events.record_names import HEADS
from scripts.inbox import record_commands
from scripts.inbox.record_layout import ENDS, HASH, KIND, PIECE_MARK, Body, Items, Parts, Table, Text, View, head_of
from scripts.inbox.record_step import JOINED, Moved
from scripts.inbox.records import Record, RecordReader, Records, Step, TooLarge, key_of, parts_of
from scripts.storage.errors import Changed, NotPermitted, StoreGone, StoreRefused, StoreSilent
from scripts.swarm import tenure

TRIES = 64
JOINED_TRIES = 2
PAUSE_S = 0.002
LONGEST_PAUSE_S = 0.1
STEP = "step"
WILDCARD = re.compile(r"[*?\[]")
COPIES_BYTES = 32 * 1024 * 1024
KEPT_READS = ("get", "lrange", "hgetall", "hkeys", "zrange")

Call = tuple[str, tuple[Any, ...], dict[str, Any]]


@contextmanager
def as_redis() -> Generator[None, None, None]:
    """A bus failure raised as the storage error the callers already handle."""
    from nats.errors import Error as BusError
    from nats.errors import TimeoutError as BusTimeout

    try:
        yield
    except StateRefused as error:
        raise NotPermitted(str(error)) from error
    except BusTimeout as error:
        raise StoreSilent(f"nats did not answer: {error}") from error
    except CallRanOut as error:
        raise StoreSilent(f"nats timed out: {error}") from error
    except (BusError, RuntimeError, OSError) as error:
        raise StoreGone(f"nats is unreachable: {error}") from error


class BucketRecords(RecordReader, Protocol):
    @property
    def logins(self) -> "BucketRecords": ...

    @property
    def bus(self) -> Any: ...


class Answering(Records):
    """Records whose bus failures are Redis errors. logins names the bucket of the login keys, when there is one beside."""

    def __init__(
        self,
        bus: Any,
        bucket: str,
        logins: str = "",
        run: Callable[[Any], Any] | None = None,
        believed_s: float = 0.0,
    ) -> None:
        super().__init__(bus, bucket, run, believed_s)
        self.logins: Answering = Answering(bus, logins, run=run, believed_s=believed_s) if logins else self

    def provision(self, replicas: int = 1) -> None:
        super().provision(replicas)
        if self.logins is not self:
            self.logins.provision(replicas)

    def many(self, keys: list[str]) -> dict[str, Record]:
        with as_redis():
            return super().many(keys)

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        with as_redis():
            return super().at_once(keys)

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        with as_redis():
            return super().below(root, beside, revision)

    def since(self, root: str, after: int, revision: int) -> dict[str, Record] | None:
        with as_redis():
            return super().since(root, after, revision)

    def moved(self, keys: list[str], after: int) -> tuple[bool, int]:
        with as_redis():
            return super().moved(keys, after)

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        with as_redis():
            return super().notes(root)

    def now_ms(self) -> int:
        with as_redis():
            return super().now_ms()

    def commit(self, step: Step) -> None:
        with tenure.write() if step.writes or step.unchecked else nullcontext(), as_redis():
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
    """The split values this process read whole, each good while its head keeps the revision it was read at. The one used
    longest ago goes first once they hold more than COPIES_BYTES. cuts is how often the connection had been lost when
    the first of them was read."""

    def __init__(self, cuts: int = 0) -> None:
        self.cuts = cuts
        self._held: OrderedDict[str, Copy] = OrderedDict()
        self._size = 0
        self._lock = Lock()

    def lend(self, body: Body, revision: int) -> bool:
        """Give body its elements when they were read at revision; whether they were. Of an older copy of a list of the
        same edition it gives the elements that were not rewritten since, and the others are left to be read."""
        parts, name = cast(Parts, body.parts), self._name(body)
        with self._lock:
            copy = self._held.get(name)
            if copy is None or copy.revision > revision:
                return False
            if copy.revision < revision and (
                not isinstance(body, Items) or not body.edition or copy.edition != body.edition
            ):
                return False
            self._held.move_to_end(name)
        parts.held = {**copy.elements}
        parts.whole = copy.revision == revision
        if isinstance(body, Items) and not parts.whole:
            for element in body.rewritten[copy.rewritten :]:
                parts.held.pop(element, None)
        return parts.whole

    def _name(self, body: Body) -> str:
        """What the copy of body is held under. Every write of a split string begins a new generation, so a string's
        copy is held under its head, where the next one replaces it."""
        parts = cast(Parts, body.parts)
        return parts.head if isinstance(body, Text) else parts.root

    def older(self, root: str, revision: int) -> Copy | None:
        """The copy of the value below root when it was read before its head came to revision."""
        with self._lock:
            copy = self._held.get(root)
        return copy if copy is not None and copy.revision < revision else None

    def keep(self, body: Body, revision: int) -> None:
        """Keep the elements of body when it read them all."""
        parts = cast(Parts, body.parts)
        if isinstance(body, Table):
            if parts.whole:
                size = sum(len(name) + len(json.dumps(row)) for name, row in parts.held.items())
                self._put(self._name(body), Copy(revision, size, {**parts.held}))
            return
        wanted = range(body.pieces) if isinstance(body, Text) else range(body.first, body.after)
        elements = {name: value for name in map(str, wanted) if isinstance(value := parts.held.get(name), str)}
        if len(elements) == len(wanted):
            size = sum(len(value.encode()) for value in elements.values())
            edition, rewritten = (body.edition, len(body.rewritten)) if isinstance(body, Items) else ("", 0)
            self._put(self._name(body), Copy(revision, size, elements, edition, rewritten))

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


@dataclass
class Joined:
    """The one step every command of a thread runs in until it is stored. failed is the error of a change that broke
    halfway, after which nothing of the step may be stored; after holds what waits until it is stored."""

    store: "RecordStore"
    step: Step
    view: View
    thread: int = field(default_factory=get_ident)
    failed: Exception | None = None
    after: list[Callable[[], object]] = field(default_factory=list[Callable[[], object]])


def joined() -> Joined | None:
    """The joined step of this thread; a thread started beside it, which has a copy of the context, is in none."""
    held: Joined | None = JOINED.get()
    return held if held is not None and held.thread == get_ident() else None


class RecordStore:
    """The keys of one bucket. With bucket a step refuses every key that belongs in another one. cuts says how often the
    connection to the records was lost."""

    def __init__(self, records: RecordReader, bucket: str = "", cuts: Callable[[], int] = int) -> None:
        self.records, self.bucket = records, bucket
        self._cuts = cuts
        self._copies = Copies()

    def _kept(self) -> Copies:
        """The copies, none of them read before the connection was last lost."""
        if self._copies.cuts != (cuts := self._cuts()):
            self._copies = Copies(cuts)
        return self._copies

    def _joined(self) -> Joined | None:
        held = joined()
        return held if held is not None and held.store is self else None

    def step(self) -> Step:
        held = self._joined()
        return Step(self.records) if held is None else held.step

    def as_one[T](self, body: Callable[[], T], keys: Iterable[str], checked: bool) -> T:
        """What record_step.as_one does. A body inside another one joins the step of that one."""
        if self._joined() is not None:
            return body()
        wanted = [*keys]
        for _ in range(JOINED_TRIES):
            step = Step(self.records)
            held = Joined(self, step, View(step, self.records.now_ms(), bucket=self.bucket))
            token = JOINED.set(held)
            try:
                self.watch(step, wanted)
                answer = body()
            except Exception:
                if checked and self._torn(step):
                    continue
                raise
            finally:
                JOINED.reset(token)
            if held.failed is not None:
                raise held.failed
            if self._stored(held, checked):
                for call in held.after:
                    call()
                return answer
        raise Moved(f"the records kept changing over {JOINED_TRIES} joined tries")

    def _stored(self, held: Joined, checked: bool) -> bool:
        """Whether the joined step is stored now; not when a record moved that it read, or without checked, wrote."""
        held.view.flush()
        step = held.step
        if not step.writes:
            return True
        if not checked:
            step.read = {name: found for name, found in step.read.items() if name in step.writes}
        try:
            self.records.commit(step)
        except TooLarge as error:
            raise StoreRefused(str(error)) from error
        except StateConflict:
            return False
        return True

    def watch(self, step: Step, keys: Iterable[str]) -> None:
        step.prefetch(head_of(key) for key in keys)

    def _view(self, step: Step, calls: list[Call]) -> View:
        """What a step sees, with the heads of the keys and the members its calls name already read together."""
        view = View(step, self.records.now_ms(), bucket=self.bucket)
        self._warm(step, view, calls)
        return view

    def _warm(self, step: Step, view: View, calls: list[Call]) -> None:
        self.watch(step, keys_of(calls))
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

    def _within(self, held: Joined, calls: list[Call]) -> list[Any]:
        """The answers to calls on a joined step. A split value nothing changed yet is lent from its copy."""
        self._warm(held.step, held.view, calls)
        for name, args, kwargs in calls:
            if name in KEPT_READS:
                entry = held.view.entry(record_commands.keys_in(name, args, kwargs)[0])
                body = entry.body
                if body is not None and body.parts is not None:
                    if not entry.changed and not body.parts.whole:
                        self._kept().lend(body, held.step.read[body.parts.head].revision)
        return self._apply(held.view, calls)

    def _apply(self, view: View, calls: list[Call]) -> list[Any]:
        return [
            args[0](Commands(view, self.read))
            if name == STEP
            else record_commands.COMMANDS[name](view, *args, **kwargs)
            for name, args, kwargs in calls
        ]

    def _unlent(self, copies: Copies, step: Step, view: View, calls: list[Call]) -> list[tuple[Body, int]]:
        """The split values calls read that copies do not answer, each with the revision of its head. Copies read before
        the connection was lost answer none."""
        unlent: list[tuple[Body, int]] = []
        lost = copies.cuts != self._cuts()
        for name, args, kwargs in calls:
            if name not in KEPT_READS:
                continue
            body = view.entry(record_commands.keys_in(name, args, kwargs)[0]).body
            if body is not None and body.parts is not None:
                revision = step.read[body.parts.head].revision
                if lost or not copies.lend(body, revision):
                    if not lost and isinstance(body, Table):
                        self._follow(copies, step, body, revision)
                    unlent.append((body, revision))
        return unlent

    def _follow(self, copies: Copies, step: Step, body: Table, revision: int) -> None:
        """Give a hash or sorted set its older copy joined with the parts written since. When the head counts another
        number of members, as after the mark of an emptied part ended, or the connection was lost meanwhile, it is left
        to be read whole."""
        parts = cast(Parts, body.parts)
        if (copy := copies.older(parts.root, revision)) is None:
            return
        found = self.records.since(parts.root, copy.revision, revision)
        if found is None or copies.cuts != self._cuts():
            return
        written = {
            name.removeprefix(f"{parts.root}."): None if one.value is None else json.loads(one.value)
            for name, one in found.items()
        }
        held = {name: row for name, row in {**copy.elements, **written}.items() if row}
        moved = any(one.revision > revision for one in found.values())
        if moved or sum(len(row) for name, row in held.items() if PIECE_MARK not in name[1:]) == len(body):
            parts.held, parts.whole, step.split = held, True, True

    def forget(self) -> None:
        """Drop every copy, so the next read of each value reads all of it. A read under way keeps to the old copies."""
        self._copies = Copies()

    def _unmoved(self, lists: list[tuple[Body, int]]) -> list[tuple[Body, int]]:
        """The values whose heads are still at the revision they were read at, so a read that runs again asks for the
        elements of the changed ones alone."""
        found = self.records.many([cast(Parts, body.parts).head for body, _ in lists]) if lists else {}
        return [(body, at) for body, at in lists if found[cast(Parts, body.parts).head].revision == at]

    def read(self, calls: list[Call], watched: Step | None = None, together: bool = False) -> list[Any]:
        """The answers to calls that only read. Values read in parts, the keys of a call that names several and every key
        of calls read together are read again when they changed meanwhile, and so is what a call failed on; a key that
        changed since watched raises Changed. In a joined step they are read once, from that step."""
        if (held := self._joined()) is not None:
            return self._within(held, calls)
        together = together or any(len(record_commands.keys_in(*call)) > 1 for call in calls)
        copies = self._kept()
        for attempt in range(TRIES):
            step = self.step()
            if watched is not None:
                names = map(head_of, keys_of(calls))
                step.read.update({name: watched.read[name] for name in names if name in watched.read})
                step.moments = watched.moments
            try:
                view = self._view(step, calls)
                unlent = self._unlent(copies, step, view, calls) if watched is None else []
                answers = self._apply(view, calls)
            except Exception:
                if not self._torn(step):
                    raise
            else:
                whole = not step.split and not (together and step.moments > 1) or not self._torn(step)
                for body, revision in unlent if whole else self._unmoved(unlent):
                    copies.keep(body, revision)
                if whole:
                    return answers
            self._still(watched)
            _pause(attempt)
        raise StoreGone(f"the records kept changing over {TRIES} tries")

    def _torn(self, step: Step) -> bool:
        """Whether a record step read changed since, so what it saw may never have been true at one moment."""
        try:
            self.records.verify(step, list(step.read))
        except StateConflict:
            return True
        return False

    def transact(self, calls: list[Call], watched: Step | None = None) -> list[Any]:
        if (held := self._joined()) is not None:
            try:
                return self._within(held, calls)
            except Exception as error:
                held.failed = error
                raise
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
                raise StoreRefused(str(error)) from error
            except StateConflict:
                self._still(watched)
            _pause(attempt)
        raise StoreGone(f"the records kept changing over {TRIES} tries")

    def _still(self, watched: Step | None) -> None:
        """Raise Changed when a watched key is what changed."""
        if watched is None:
            return
        try:
            self.records.verify(watched, list(watched.read))
        except StateConflict:
            raise Changed("Watched variable changed.") from None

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

    def key_names(self, pattern: str) -> list[str]:
        """The keys below a pattern that ends in :*, listed without a read of any record, so one that ended a moment ago
        may still be named. Any other * stands for one whole segment."""
        above = ".".join("*" if part == "*" else key_of(part) for part in pattern.removesuffix(":*").split(":"))
        with as_redis():
            found = cast(Records, self.records).matching(f"{HEADS}.{above}.>")
        return [":".join(parts_of(name)[1:]) for name in found]

    def hash_page(self, name: str, cursor: int, count: int) -> tuple[int, dict[str, str]]:
        with as_redis():
            view = View(self.step(), self.records.now_ms(), bucket=self.bucket)
            table = cast(Table | None, view.held(name, HASH))
            if table is None:
                return 0, {}
            if table.parts is None:
                rows = list((table.inline or {}).items())
                end = cursor + count
                return (end if end < len(rows) else 0), dict(rows[cursor:end])
            names, after = cast(Records, self.records).stored(cursor, root=table.parts.root, count=count)
            prefix = f"{table.parts.root}."
            selected = [
                (key.removeprefix(prefix), sequence)
                for key, sequence in sorted(names.items(), key=lambda row: row[1])
                if key.startswith(prefix) and PIECE_MARK not in key.removeprefix(prefix)[1:]
            ]
            if len(selected) > count:
                selected = selected[:count]
                after = selected[-1][1] + 1
            table.parts.load(part for part, _ in selected)
            fields = {
                member for part, _ in selected for member in cast(dict[str, Any], table.parts.held.get(part) or {})
            }
            return after, table.some(fields)


def _lives(notes: Mapping[str, str], now: int) -> bool:
    ends = int(notes.get(ENDS) or 0)
    return not ends or ends > now
