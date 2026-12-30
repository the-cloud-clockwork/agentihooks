"""Hive records and logins written to both state stores: one store leads, the other follows key by key.

AGENTIHOOKS_HIVE_WRITE_BOTH lists the buckets. Redis leads, and readers use the store the bucket switch names, so that
switch moves readers only. With AGENTIHOOKS_HIVE_WRITE_LEAD=nats NATS leads and is read, and Redis follows. A delete or
a revocation reaches the follower with the write that made it.
"""

import os
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future
from functools import partial
from typing import Any

from scripts.events import state
from scripts.events.bus import StateConflict, StateEntry, StateRefused, StateStore
from scripts.events.config import BACKEND_ENV, DEFAULT_BACKEND
from scripts.events.redis_state import RedisStateStore

BOTH_ENV = "AGENTIHOOKS_HIVE_WRITE_BOTH"
LEAD_ENV = "AGENTIHOOKS_HIVE_WRITE_LEAD"
LOGINS = "hive-credentials"
SERVICES = "services"
MASTERS = "masters"
BUCKETS = ("hives", LOGINS)
TRIES = 16
PAUSE_S = 60.0
FOLLOW_S = 3.0
SLOW_S = 1.0
_PAUSED: dict[str, float] = {}


def buckets(environ: Mapping[str, str] = os.environ) -> frozenset[str]:
    listed = frozenset(name.strip() for name in (environ.get(BOTH_ENV) or "").split(",") if name.strip())
    if unknown := sorted(listed.difference(BUCKETS)):
        raise ValueError(f"{BOTH_ENV} cannot list {', '.join(unknown)}; known: {', '.join(BUCKETS)}")
    return listed


def nats_leads(environ: Mapping[str, str] = os.environ) -> bool:
    lead = (environ.get(LEAD_ENV) or "").strip()
    if lead not in ("", "nats"):
        raise ValueError(f"{LEAD_ENV} cannot be {lead}; it is empty for Redis, or nats")
    return bool(lead)


def open_copy(bucket: str) -> StateStore:
    if (os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND) == DEFAULT_BACKEND:
        raise ValueError(f"{BACKEND_ENV} names no bus this process shares with others")
    return state.open_state(bucket, {**os.environ, state.BUS_BUCKETS_ENV: bucket})


def _within(call: Callable[[], object], seconds: float) -> None:
    """Run the call on a thread of its own and raise its error, or TimeoutError once the seconds are over; the call then
    ends by itself."""
    ended: Future[object] = Future()

    def run() -> None:
        try:
            ended.set_result(call())
        except BaseException as error:
            ended.set_exception(error)

    threading.Thread(target=run, name="agentihooks-hive-follow", daemon=True).start()
    ended.result(timeout=seconds)


def failures() -> tuple[type[BaseException], ...]:
    try:
        from nats.errors import Error
    except ModuleNotFoundError:
        return (ModuleNotFoundError, OSError, RuntimeError, ValueError, StateConflict, StateRefused)
    return (Error, OSError, RuntimeError, ValueError, StateConflict, StateRefused)


def settle(source: StateStore, copy: Any, key: str) -> bool:
    """Bring one key of the following store to what the leading one holds, a missing key included; True when it wrote.

    The follower is read first and written at the revision read, so two writers cannot leave an older value behind."""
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
    raise StateConflict(f"a {key.partition('.')[0]} key kept changing while one store followed the other")


class BothStores:
    def __init__(
        self, bucket: str, redis: RedisStateStore, copy: Callable[[], Any], reads_copy: bool, nats_leads: bool = False
    ) -> None:
        self.bucket = bucket
        self._redis = redis
        self._copy = copy
        self._reads_copy = reads_copy or nats_leads
        self._nats_leads = nats_leads

    @property
    def authority(self) -> Any:
        """The leading store, which a write reads before it writes."""
        return self._copy() if self._nats_leads else self._redis

    def _reader(self) -> Any:
        return self._copy() if self._reads_copy else self._redis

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
        """The write to the leading store stands whatever happens here. While nobody reads the follower, a miss is printed
        and never raised, the follower is waited for at most FOLLOW_S, and a miss or a wait of SLOW_S leaves it out for
        PAUSE_S. While Redis leads and readers use NATS, a new login NATS missed is raised; the service index and the
        master list never are, since both are only read from the leading store. A revocation calls finish instead."""
        if self._reads_copy and not self._nats_leads:
            return self._follow_for_readers(key)
        if time.monotonic() < _PAUSED.get(self.bucket, 0.0):
            if self.bucket == LOGINS:
                self._missed(key, "left out after a miss or a slow answer")
            return
        since = time.monotonic()
        try:
            _within(partial(self._settle, key), FOLLOW_S)
            if time.monotonic() - since < SLOW_S:
                return
        except Exception as error:
            self._missed(key, type(error).__name__)
        _PAUSED[self.bucket] = time.monotonic() + PAUSE_S

    def _settle(self, key: str) -> bool:
        if self._nats_leads:
            return settle(self._copy(), self._redis, key)
        return settle(self._redis, self._copy(), key)

    def _follow_for_readers(self, key: str) -> None:
        try:
            self._settle(key)
        except failures() as error:
            self._missed(key, type(error).__name__)
            if self.bucket != LOGINS or key in (SERVICES, MASTERS):
                return
            entry = self._redis.get(key)
            if entry is not None and entry.value:
                raise

    def finish(self, *keys: str) -> bool:
        """Settle these keys or raise, for a revocation that may not pass as done while the follower still holds the
        login; True when it was behind on any of them."""
        return any([self._settle(key) for key in keys])

    def _missed(self, key: str, why: str) -> None:
        kind = key.partition(".")[0] if self.bucket == LOGINS else "record"
        reached, missed = ("NATS", "Redis") if self._nats_leads else ("Redis", "NATS")
        print(f"{self.bucket}: a {kind} write reached {reached} but not {missed} ({why})", file=sys.stderr)


def authority(store: StateStore) -> StateStore:
    """The store a read before a write uses."""
    return store.authority if isinstance(store, BothStores) else store


def fill(redis: Any, bucket: str, held: Mapping[str, bytes], copy: Any, apply: bool, nats_leads: bool = False) -> str:
    """Settle every key either store holds; held is what NATS holds now. Counts only, unless apply."""
    from scripts.events import state_copy

    kept = state_copy.read_redis(redis, bucket).values
    lead, follower = (held, kept) if nats_leads else (kept, held)
    if follower and not lead:
        first, second = ("NATS", "Redis") if nats_leads else ("Redis", "NATS")
        raise ValueError(f"{bucket}: its {first} store is empty, so {second} is not emptied after it")
    behind = sorted(key for key in {*lead, *follower} if lead.get(key) != follower.get(key))
    if apply:
        for key in behind:
            store = _source(redis, bucket, key)
            settle(copy if nats_leads else store, store if nats_leads else copy, key)
    gone = sum(key not in lead for key in behind)
    done = "settled" if apply else "to settle"
    return f"{bucket}: redis keys {len(kept)}, nats keys {len(held)}, {done} {len(behind)}, {gone} of them deletes"


def settle_all(redis: Any, apply: bool) -> str:
    """Settle every listed bucket: the first fill, and the repair after a write that reached only Redis."""
    from scripts.events.config import BusConfig
    from scripts.events.state_copy import NatsTarget

    if not (listed := sorted(buckets())):
        raise ValueError(f"{BOTH_ENV} lists no bucket, so no store follows Redis")
    leads, target = nats_leads(), NatsTarget(BusConfig.from_environ(os.environ))
    try:
        return "\n".join(
            fill(redis, bucket, target.entries(bucket) or {}, open_copy(bucket), apply, leads) for bucket in listed
        )
    finally:
        target.close()


def _source(redis: Any, bucket: str, key: str) -> RedisStateStore:
    from scripts.hive.auth import PREFIX

    if bucket == LOGINS:
        return RedisStateStore(redis, "credentials", PREFIX)
    return RedisStateStore(redis, "hive-machines" if key == "removed-machines" else f"hive-{key}")
