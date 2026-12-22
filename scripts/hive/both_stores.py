"""Hive records and logins written to both state stores: Redis is the only write authority, NATS follows key by key.

AGENTIHOOKS_HIVE_WRITE_BOTH lists the buckets. Readers use the store the bucket switch names, so the switch moves
readers only, in either direction, and a delete or a revocation reaches NATS with the write that made it.
"""

import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from scripts.events import state
from scripts.events.bus import StateConflict, StateEntry, StateRefused, StateStore
from scripts.events.redis_state import RedisStateStore

BOTH_ENV = "AGENTIHOOKS_HIVE_WRITE_BOTH"
LOGINS = "hive-credentials"
SERVICES = "services"
MASTERS = "masters"
BUCKETS = ("hives", LOGINS)
TRIES = 16
PAUSE_S = 60.0
_PAUSED: dict[str, float] = {}


def buckets(environ: Mapping[str, str] = os.environ) -> frozenset[str]:
    listed = frozenset(name.strip() for name in (environ.get(BOTH_ENV) or "").split(",") if name.strip())
    if unknown := sorted(listed.difference(BUCKETS)):
        raise ValueError(f"{BOTH_ENV} cannot list {', '.join(unknown)}; known: {', '.join(BUCKETS)}")
    return listed


def open_copy(bucket: str) -> StateStore:
    return state.open_state(bucket, {**os.environ, state.BUS_BUCKETS_ENV: bucket})


def failures() -> tuple[type[BaseException], ...]:
    from nats.errors import Error

    return (Error, OSError, RuntimeError, ValueError, StateConflict, StateRefused)


def settle(source: RedisStateStore, copy: Any, key: str) -> bool:
    """Bring one NATS key to what Redis holds, a missing key included; True when it wrote.

    NATS is read before Redis and written at the revision read, so two writers cannot leave an older value behind."""
    wrote = False
    for _ in range(TRIES):
        held, entry = copy.get(key), source.get(key)
        if (held and held.value) == (entry and entry.value):
            return wrote
        try:
            if entry is None:
                copy.delete(key, held.revision)
            elif held is None:
                copy.create(key, entry.value)
            else:
                copy.update(key, entry.value, held.revision)
        except StateConflict:
            continue
        wrote = True
    raise StateConflict(f"a {key.partition('.')[0]} key kept changing while NATS followed Redis")


class BothStores:
    def __init__(self, bucket: str, authority: RedisStateStore, copy: Callable[[], Any], reads_copy: bool) -> None:
        self.bucket = bucket
        self.authority = authority
        self._copy = copy
        self._reads_copy = reads_copy

    def _reader(self) -> Any:
        return self._copy() if self._reads_copy else self.authority

    def get(self, key: str) -> StateEntry | None:
        return self._reader().get(key)

    def get_many(self, keys: list[str]) -> list[StateEntry | None]:
        return self._reader().get_many(keys)

    def watch(self, key: str, from_revision: int = 0) -> Iterator[StateEntry]:
        return self._reader().watch(key, from_revision)

    def create(self, key: str, value: bytes) -> int:
        revision = self.authority.create(key, value)
        self.follow(key)
        return revision

    def update(self, key: str, value: bytes, revision: int) -> int:
        written = self.authority.update(key, value, revision)
        self.follow(key)
        return written

    def delete(self, key: str, revision: int) -> int:
        written = self.authority.delete(key, revision)
        self.follow(key)
        return written

    def follow(self, key: str) -> None:
        """The Redis write stands whatever happens here. NATS missing a record is printed, and paused, so a beat goes
        on. NATS missing a new login is raised when its readers look it up there; the service index and the
        master list never are, since both are only read from Redis. A revocation calls finish instead."""
        if self.bucket == LOGINS:
            return self._follow_login(key)
        if not self._reads_copy and time.monotonic() < _PAUSED.get(self.bucket, 0.0):
            return
        try:
            settle(self.authority, self._copy(), key)
        except failures() as error:
            _PAUSED[self.bucket] = time.monotonic() + PAUSE_S
            self._missed("record", error)

    def _follow_login(self, key: str) -> None:
        try:
            settle(self.authority, self._copy(), key)
        except failures() as error:
            self._missed(key.partition(".")[0], error)
            entry = self.authority.get(key)
            if self._reads_copy and key not in (SERVICES, MASTERS) and entry is not None and entry.value:
                raise

    def finish(self, *keys: str) -> bool:
        """Settle these keys or raise, for a revocation that may not pass as done while NATS still holds the login;
        True when NATS was behind on any of them."""
        return any([settle(self.authority, self._copy(), key) for key in keys])

    def _missed(self, kind: str, error: BaseException) -> None:
        print(f"{self.bucket}: a {kind} write reached Redis but not NATS ({type(error).__name__})", file=sys.stderr)


def authority(store: StateStore) -> StateStore:
    """The store a read before a write uses."""
    return store.authority if isinstance(store, BothStores) else store


def fill(redis: Any, bucket: str, held: Mapping[str, bytes], copy: Any, apply: bool) -> str:
    """Settle every key either store holds; held is what NATS holds now. Counts only, unless apply."""
    from scripts.events import state_copy

    source = state_copy.read_redis(redis, bucket).values
    if held and not source:
        raise ValueError(f"{bucket}: its Redis store is empty, so NATS is not emptied after it")
    behind = sorted(key for key in {*source, *held} if source.get(key) != held.get(key))
    if apply:
        for key in behind:
            settle(_source(redis, bucket, key), copy, key)
    gone = sum(key not in source for key in behind)
    done = "settled" if apply else "to settle"
    return f"{bucket}: redis keys {len(source)}, nats keys {len(held)}, {done} {len(behind)}, {gone} of them deletes"


def settle_all(redis: Any, apply: bool) -> str:
    """Settle every listed bucket: the first fill, and the repair after a write that reached only Redis."""
    from scripts.events.config import BusConfig
    from scripts.events.state_copy import NatsTarget

    if not (listed := sorted(buckets())):
        raise ValueError(f"{BOTH_ENV} lists no bucket, so no store follows Redis")
    target = NatsTarget(BusConfig.from_environ(os.environ))
    try:
        return "\n".join(
            fill(redis, bucket, target.entries(bucket) or {}, open_copy(bucket), apply) for bucket in listed
        )
    finally:
        target.close()


def _source(redis: Any, bucket: str, key: str) -> RedisStateStore:
    from scripts.hive.auth import PREFIX

    if bucket == LOGINS:
        return RedisStateStore(redis, "credentials", PREFIX)
    return RedisStateStore(redis, "hive-machines" if key == "removed-machines" else f"hive-{key}")
