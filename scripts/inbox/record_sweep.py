"""Drops the parts of split values that no key uses any more, some of them at a time and only while the keys are in NATS."""

import json
import sys
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from functools import partial
from itertools import batched, groupby
from typing import Any

from nats.errors import Error as BusError
from nats.js.errors import APIError, NotFoundError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError
from redis.exceptions import TimeoutError as RedisTimeout

from scripts.events.bus import StateConflict
from scripts.events.record_names import LAB_BUCKET, LOGIN_BUCKET
from scripts.inbox.record_client import GATE, ON_RECORDS, open_records, side_of
from scripts.inbox.record_layout import HEADS, PARTS
from scripts.inbox.record_store import Answering, as_redis
from scripts.inbox.records import Records, Step

UNNAMED_MS = 15 * 60_000
KEYS_AT_ONCE = 50
PARTS_AT_ONCE = 250
MOST = 5_000
LONGEST_S = 20.0
EVERY_S = 600.0
EVERY_KEY = (RedisConnectionError, RedisTimeout, NoPermissionError, BusError, OSError, RuntimeError)

Head = Mapping[str, Any] | None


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


def _left_over(name: str, head: Head, written_at: int, now: int) -> bool:
    """Whether no reader can reach the part. A generation no head names is left alone for a while, because its step may
    not be stored yet."""
    named = head is not None and head.get("g") == name.rsplit(".", 2)[1]
    return _unused(name, head) and (named or now - written_at > UNNAMED_MS)


class Sweeper:
    """Sweeps one bucket, going on where the last call stopped. gate is the bucket that says where its keys are."""

    def __init__(self, records: Records, gate: Records | None = None) -> None:
        self.records, self.gate = records, gate or records
        self.failed: dict[str, str] = {}
        self._after = ""

    def sweep(self, may_go_on: Callable[[], bool] = lambda: True) -> Swept | None:
        """Drop up to MOST unused parts within LONGEST_S; None when the bucket is missing or its keys are not in NATS.

        Each step that drops something reads the gate and the key's head first, and the first part of a generation goes
        before its others, because a step that is about to name them checks that one."""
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
        """One time stands for the whole call, so of parts stored one after another no later one looks older."""
        stop, now = time.monotonic() + LONGEST_S, self.records.now_ms()
        looked = gone = 0
        self.failed = {}
        for page in self._pages():
            if gone >= MOST or time.monotonic() > stop or not may_go_on():
                return Swept(looked, gone, True)
            looked += len(page)
            written = self.records.written([name for _, name in page])
            for key, rows in groupby(page, key=lambda row: row[0]):
                held = {name: written[name] for _, name in rows if name in written}
                try:
                    dropped = self.records.run(partial(self._drop, key, held, now)) if held else 0
                except StateConflict:
                    continue
                except Exception as error:
                    self._leave_out(key, error)
                    continue
                if dropped is None:
                    return Swept(looked, gone, True)
                gone += dropped
        return Swept(looked, gone, False)

    def _leave_out(self, key: str, error: Exception) -> None:
        """Go on without a key that fails by itself. What fails for every key ends the call: a timeout, a lost
        connection, a missing right or a missing bucket."""
        cause = error.__cause__ or error
        if isinstance(cause, NotFoundError) or isinstance(error, EVERY_KEY) and not isinstance(cause, APIError):
            raise error
        self.failed.setdefault(key, f"{type(error).__name__}: {error}")

    def _pages(self) -> Generator[list[tuple[str, str]], None, None]:
        """The unused parts with their keys, PARTS_AT_ONCE together, from the key after the last one that was done."""
        owned: dict[str, list[str]] = {}
        for name in self.records.names(PARTS):
            owned.setdefault(_key_of(name), []).append(name)
        for keys in batched(sorted(key for key in owned if key > self._after), KEYS_AT_ONCE):
            heads = self.records.many([f"{HEADS}.{key}" for key in keys])
            unused: list[tuple[str, str]] = []
            for key in keys:
                try:
                    head = _head(heads[f"{HEADS}.{key}"].value)
                    unused += [(key, name) for name in sorted(owned[key]) if _unused(name, head)]
                except Exception as error:
                    self._leave_out(key, error)
            for page in batched(unused, PARTS_AT_ONCE):
                yield [*page]
            self._after = keys[-1]
        self._after = ""

    def _drop(self, key: str, written: Mapping[str, int], now: int, step: Step) -> int | None:
        """How many of a key's parts went, None once its keys are not in NATS any more."""
        if not self._open(step):
            return None
        head = _head(step.get(f"{HEADS}.{key}"))
        stale = [name for name, written_at in written.items() if _left_over(name, head, written_at, now)]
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
    return [Sweeper(Answering(swarm.bus, LOGIN_BUCKET), swarm)]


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
