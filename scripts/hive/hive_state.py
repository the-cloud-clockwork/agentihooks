"""Hive records, the hive index and hive credentials through the swarm state protocol.

On Redis each hive's record gets its own store, so a member's ACL user is granted its own record and no other.
"""

import json
from collections.abc import Callable
from functools import partial
from typing import Any

from scripts.events import state
from scripts.events.bus import StateConflict, StateStore
from scripts.events.redis_state import RedisStateStore
from scripts.hive import both_stores
from scripts.swarm.keyspace import ROOT

RECORDS = "hives"
CREDENTIALS = "hive-credentials"
# A hive id starts with a letter or digit, so this key never names a hive.
INDEX = "_index"
LEGACY_INDEX = f"{ROOT}:hives"
TRIES = 16
KEEP = object()
_OPENED: dict[str, StateStore] = {}


def on_redis(bucket: str = RECORDS) -> bool:
    return state.backend(bucket=bucket) == "redis"


def _bus(bucket: str) -> StateStore:
    if bucket not in _OPENED:
        _OPENED[bucket] = state.open_state(bucket)
    return _OPENED[bucket]


def _copy(bucket: str) -> StateStore:
    if bucket not in _OPENED:
        _OPENED[bucket] = both_stores.open_copy(bucket)
    return _OPENED[bucket]


def forget() -> None:
    _OPENED.clear()


state.after_fork(forget)


def _chosen(bucket: str, held: RedisStateStore) -> StateStore:
    if bucket in both_stores.buckets():
        leads = both_stores.nats_leads()
        return both_stores.BothStores(bucket, held, partial(_copy, bucket), not on_redis(bucket), leads)
    return held if on_redis(bucket) else _bus(bucket)


def records(client: Any, hive_id: str) -> StateStore:
    return _chosen(RECORDS, RedisStateStore(client, f"hive-{hive_id}"))


def credentials(client: Any, prefix: str) -> StateStore:
    return _chosen(CREDENTIALS, RedisStateStore(client, "credentials", prefix))


def read(store: StateStore, key: str, legacy: Callable[[], object] = lambda: None) -> Any:
    entry = store.get(key)
    if entry is None:
        return legacy()
    return json.loads(entry.value) if entry.value else None


def amend(
    store: StateStore, key: str, change: Callable[[Any], Any], legacy: Callable[[], object] = lambda: None
) -> Any:
    """Writes change(current) at the revision it read, retrying on a race; KEEP writes nothing, None removes."""
    held = both_stores.authority(store)
    for _ in range(TRIES):
        entry = held.get(key)
        if entry is None:
            current = legacy()
        else:
            current = json.loads(entry.value) if entry.value else None
        changed = change(current)
        if changed is KEEP:
            return current
        if changed is None and current is None:
            return None
        value = b"" if changed is None else json.dumps(changed).encode()
        try:
            if entry is None:
                store.create(key, value)
            else:
                store.update(key, value, entry.revision)
            return changed
        except StateConflict:
            continue
    raise StateConflict(f"hive state key {key!r} kept changing")


def _legacy_index(client: Any) -> Callable[[], list[str]]:
    return lambda: sorted(client.smembers(LEGACY_INDEX)) if on_redis() else []


def index(client: Any) -> list[str]:
    return read(records(client, INDEX), INDEX, _legacy_index(client)) or []


def indexed(client: Any, hive_id: str, present: bool) -> None:
    def change(current):
        ids = set(current or ())
        wanted = ids | {hive_id} if present else ids - {hive_id}
        return KEEP if wanted == ids and current is not None else sorted(wanted)

    amend(records(client, INDEX), INDEX, change, _legacy_index(client))
    if on_redis() or RECORDS in both_stores.buckets():
        (client.sadd if present else client.srem)(LEGACY_INDEX, hive_id)
