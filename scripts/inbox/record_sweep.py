"""Drops the parts of split values that no key uses any more, some of them at a time and only while the keys are in NATS."""

import json
import sys
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from itertools import batched, groupby
from typing import Any

from nats.errors import Error as BusError
from nats.js.errors import APIError, NotFoundError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict
from scripts.events.record_names import CHECKS, HEADS, LAB_BUCKET, PARTS
from scripts.inbox.record_client import GATE, ON_RECORDS, open_records, side_of
from scripts.inbox.record_store import Answering, as_redis
from scripts.inbox.records import WRITTEN, Records, Step, Write, parts_of

UNNAMED_MS = 15 * 60_000
PLACE = f"{CHECKS}.sweep"
PARTS_AT_ONCE = 250
MOST = 5_000
LONGEST_S = 20.0
EVERY_S = 600.0
EVERY_KEY = (RedisConnectionError, RedisTimeout, NoPermissionError, BusError, OSError, RuntimeError)

Head = Mapping[str, Any] | None


@dataclass(frozen=True)
class Unused:
    """The parts of one generation that no key uses, in order. named says the key still uses other parts of it."""

    key: str
    root: str
    names: list[str]
    named: bool


@dataclass(frozen=True)
class Swept:
    """How many parts no key uses were looked at and removed, and whether some were not looked at yet."""

    looked: int
    gone: int
    more: bool


def _key_of(name: str) -> str:
    return name.removeprefix(f"{PARTS}.").rsplit(".", 2)[0]


def _head(raw: bytes | None) -> Head:
    return json.loads(raw) if raw is not None else None


def _unused(name: str, head: Head) -> bool:
    """Whether a key with this head has no use for the part called name: its value is of another generation, or the
    element left the list."""
    _, generation, element = name.rsplit(".", 2)
    if head is None or head.get("g") != generation:
        return True
    return "a" in head and not head["a"] <= int(element) < head["z"]


def _unused_of(key: str, names: list[str], head: Head) -> list[Unused]:
    found: list[Unused] = []
    for root, parts in groupby(sorted(names), key=lambda name: name.rpartition(".")[0]):
        if unused := [name for name in parts if _unused(name, head)]:
            found.append(Unused(key, root, unused, head is not None and head.get("g") == root.rpartition(".")[2]))
    return found


def _old(unused: Unused, written: Mapping[str, int], now: int) -> list[str]:
    """The parts to drop: those that are still held, all of them or none while no head names their generation."""
    held = [name for name in unused.names if name in written]
    if unused.named or all(now - written[name] > UNNAMED_MS for name in held):
        return held
    return []


class Sweeper:
    """Sweeps one bucket, going on where the last call stopped, which the bucket itself keeps under PLACE. gate is the
    bucket that says where its keys are."""

    def __init__(self, records: Records, gate: Records | None = None) -> None:
        self.records, self.gate = records, gate or records
        self.failed: dict[str, str] = {}
        self._from = 0

    def sweep(self, may_go_on: Callable[[], bool] = lambda: True) -> Swept | None:
        """Drop about MOST unused parts in about LONGEST_S; None when the bucket is missing or its keys are not in NATS.

        Each step that drops something reads the gate and the key's head first. A generation no head names goes as a
        whole, once its youngest part is older than UNNAMED_MS, because its step may not be stored yet. Its first part
        goes first, and no other one unless that one went: a step that is about to name them checks that one."""
        with as_redis():
            try:
                return self._sweep(may_go_on) if self._open() else None
            except NotFoundError:
                return None
            except RedisConnectionError as error:
                if isinstance(error.__cause__, NotFoundError):
                    return None
                raise

    def _open(self, step: Step | None = None) -> bool:
        if step is not None and self.gate is self.records:
            return side_of(step.get(GATE)) == ON_RECORDS
        return side_of(self.gate.get(GATE).value) == ON_RECORDS

    def _sweep(self, may_go_on: Callable[[], bool]) -> Swept:
        kept = self.records.get(PLACE).value
        self._from = int(kept) if kept else 0
        swept = self._walk(may_go_on)
        self._keep_place()
        return swept

    def _keep_place(self) -> None:
        self.records.load({PLACE: Write(str(self._from).encode())})

    def _walk(self, may_go_on: Callable[[], bool]) -> Swept:
        stop, now = time.monotonic() + LONGEST_S, self.records.now_ms()
        looked = gone = 0
        self.failed = {}

        def enough() -> bool:
            return gone >= MOST or time.monotonic() > stop or not may_go_on()

        for page in self._pages():
            if enough():
                return Swept(looked, gone, True)
            looked += sum(len(unused.names) for unused in page)
            written = self._written(page)
            for unused in page:
                for number, some in enumerate(batched(_old(unused, written, now), PARTS_AT_ONCE)):
                    if number and enough():
                        return Swept(looked, gone, True)
                    try:
                        dropped = self.records.run(partial(self._drop, unused.key, some))
                    except StateConflict:
                        break
                    except Exception as error:
                        self._leave_out(unused.key, error)
                        break
                    if dropped is None:
                        return Swept(looked, gone, True)
                    gone += dropped
        return Swept(looked, gone, False)

    def _written(self, page: list[Unused]) -> dict[str, int]:
        """When each part of a page that is held was written; a large generation is read in one listing."""
        if len(page) == 1 and len(page[0].names) > PARTS_AT_ONCE:
            return {name: int(notes.get(WRITTEN) or 0) for name, notes in self.records.notes(page[0].root).items()}
        return self.records.written([name for unused in page for name in unused.names])

    def _leave_out(self, key: str, error: Exception) -> None:
        """Go on without a key that fails by itself. What fails for every key ends the call: a timeout, a lost
        connection, a missing right or a missing bucket."""
        cause = error.__cause__ or error
        if isinstance(cause, NotFoundError) or isinstance(error, EVERY_KEY) and not isinstance(cause, APIError):
            raise error
        self.failed.setdefault(key, f"{type(error).__name__}: {error}")

    def _pages(self) -> Generator[list[Unused], None, None]:
        """The unused parts by generation, about PARTS_AT_ONCE together, in the order they were stored from _from on.
        A generation of more parts is a page of its own. One that no head names comes whole and once, whichever of its
        parts is met first. After each page of names comes an empty list, so a call that finds nothing can stop too."""
        judged = set[str]()
        while True:
            names, after = self.records.stored(self._from)
            owned: dict[str, list[str]] = {}
            for name in names:
                if name.startswith(f"{PARTS}."):
                    owned.setdefault(_key_of(name), []).append(name)
            heads = self.records.many([f"{HEADS}.{key}" for key in owned])
            page: list[Unused] = []
            for key, held in owned.items():
                try:
                    unused_ones = _unused_of(key, held, _head(heads[f"{HEADS}.{key}"].value))
                    found = [self._whole(unused) for unused in unused_ones if unused.root not in judged]
                except Exception as error:
                    self._leave_out(key, error)
                    continue
                for unused in found:
                    if not unused.named:
                        judged.add(unused.root)
                    if page and sum(len(other.names) for other in page) + len(unused.names) > PARTS_AT_ONCE:
                        yield page
                        page = []
                    if not page:
                        self._from = names[held[0]]
                    page.append(unused)
            if page:
                yield page
            self._from = after
            if not after:
                return
            self._keep_place()
            yield []

    def _whole(self, unused: Unused) -> Unused:
        """A generation no head names with all its parts, those outside the page of names too."""
        if unused.named:
            return unused
        return replace(unused, names=sorted(self.records.names(*parts_of(unused.root))))

    def _drop(self, key: str, names: tuple[str, ...], step: Step) -> int | None:
        """How many of a key's parts went, None once its keys are not in NATS any more."""
        if not self._open(step):
            return None
        head = _head(step.get(f"{HEADS}.{key}"))
        stale = [name for name in names if _unused(name, head)]
        for name in stale:
            step.put_part(name, None, False)
        return len(stale)

    def report(self, may_go_on: Callable[[], bool] = lambda: True) -> None:
        """Sweep once and log one line about it, none for a bucket that is passed over."""
        name = self.records.bucket
        try:
            swept = self.sweep(may_go_on)
        except Exception as error:
            print(f"record sweep: {name} failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
            return
        if self.failed and swept is not None:
            key, why = next(iter(self.failed.items()))
            print(
                f"record sweep: {name} left out {len(self.failed)} keys, {key} for {why}", file=sys.stderr, flush=True
            )
        if swept is not None:
            more = "more waiting" if swept.more else "none waiting"
            print(f"record sweep: {name} looked at {swept.looked}, removed {swept.gone}, {more}", flush=True)


def hub_sweepers() -> list[Sweeper]:
    """The swarm's keys and the CI lab's, which move on their own and so have their own gate."""
    swarm = open_records()
    return [Sweeper(swarm), Sweeper(Answering(swarm.bus, LAB_BUCKET))]


def login_sweepers() -> list[Sweeper]:
    """The login keys move with the swarm's, so their bucket has no gate of its own."""
    swarm = open_records()
    return [Sweeper(swarm.logins, swarm)]


class Sweeps:
    """The sweep of some buckets, over connections that are opened by the first call that can."""

    def __init__(self, opened: Callable[[], list[Sweeper]]) -> None:
        self._opened = opened
        self._sweepers: list[Sweeper] = []

    def run(self, may_go_on: Callable[[], bool] = lambda: True) -> None:
        try:
            with as_redis():
                self._sweepers = self._sweepers or self._opened()
        except Exception as error:
            print(f"record sweep: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        for sweeper in self._sweepers:
            sweeper.report(may_go_on)
