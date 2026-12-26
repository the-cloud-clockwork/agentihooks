"""The names state store behind the swarm name registry, with reads of the Redis keys written before it."""

import hashlib
import json
from collections.abc import Callable
from typing import Any

from scripts.events import state
from scripts.events.bus import StateConflict, StateEntry, StateStore

BUCKET = "names"
WRITE_TRIES = 16
WHOLE = ("number", "spawned_at", "retired_at")
MISSING = object()
KEEP = object()
_OPENED = {}


class NamingError(RuntimeError):
    pass


def state_key(kind: str, part: str) -> str:
    return f"{kind}.{hashlib.sha256(part.encode()).hexdigest()}"


def shared_store(client: Any) -> StateStore:
    if state.backend(bucket=BUCKET) == "redis":
        from scripts.events.redis_state import RedisStateStore

        return RedisStateStore(client, BUCKET)
    if BUCKET not in _OPENED:
        _OPENED[BUCKET] = state.open_state(BUCKET)
    return _OPENED[BUCKET]


def forget() -> None:
    _OPENED.clear()


state.after_fork(forget)


def value(entry: StateEntry | None) -> Any:
    if entry is None:
        return MISSING
    return json.loads(entry.value) if entry.value else None


def read_many(store: StateStore, keys: list[str]) -> list[StateEntry | None]:
    many = getattr(store, "get_many", None)
    return many(keys) if many is not None else [store.get(key) for key in keys]


def row(raw: dict[str, str]) -> dict[str, Any] | None:
    return {k: int(v) if k in WHOLE else v for k, v in raw.items()} if raw else None


class NameState:
    """Legacy readers take the Redis client and run only on the Redis backend, for keys the store lacks."""

    def __init__(self, redis: Any, shared: StateStore | None = None):
        self.shared = shared if shared is not None else shared_store(redis)
        self.legacy = redis if state.backend(bucket=BUCKET) == "redis" else None

    def watched(self, legacy_key: str) -> list[str]:
        """The Redis keys a transaction watches to see a registry key change, its legacy key and the store; none on the
        bus, where revisions covers them."""
        return [legacy_key, self.shared.watch_key] if self.legacy is not None else []

    def revisions(self, *pairs: tuple[str, str]) -> tuple[int, ...]:
        """The store revisions of registry keys a Redis watch cannot see, 0 for a missing key; empty on the Redis
        backend, where watched covers them."""
        if self.legacy is not None:
            return ()
        entries = read_many(self.shared, [state_key(kind, part) for kind, part in pairs])
        return tuple(0 if entry is None else entry.revision for entry in entries)

    def views(self, reader: Any) -> tuple[StateStore, Any]:
        if reader is None or self.legacy is None:
            return self.shared, self.legacy
        from scripts.events.redis_state import RedisStateStore

        return RedisStateStore(reader, BUCKET), reader

    def get(self, kind: str, part: str, legacy: Callable[[Any], Any], reader: Any = None) -> Any:
        return self.read(kind, part, legacy, reader)[0]

    def read(
        self, kind: str, part: str, legacy: Callable[[Any], Any], reader: Any = None
    ) -> tuple[Any, tuple[int, ...]]:
        """The value of a registry key and, from the same read, what revisions gives for it."""
        shared, client = self.views(reader)
        entry = shared.get(state_key(kind, part))
        revisions = () if self.legacy is not None else (0 if entry is None else entry.revision,)
        found = value(entry)
        if found is MISSING:
            found = legacy(client) if client is not None else None
        return found, revisions

    def get_many(self, kind: str, parts: list[str], legacy: Callable[[Any, list[str]], list[Any]]) -> list[Any]:
        """legacy takes the client and the parts the store lacks, and answers their values in that order."""
        values = [value(entry) for entry in read_many(self.shared, [state_key(kind, part) for part in parts])]
        missing = list(dict.fromkeys(part for part, found in zip(parts, values) if found is MISSING))
        found = dict(zip(missing, legacy(self.legacy, missing))) if missing and self.legacy is not None else {}
        return [found.get(part) if current is MISSING else current for part, current in zip(parts, values)]

    def amend(self, kind: str, part: str, change: Callable[[Any], Any], legacy: Callable[[Any], Any]) -> Any:
        return self.write(state_key(kind, part), change, legacy)

    def write(self, key: str, change: Callable[[Any], Any], legacy: Callable[[Any], Any]) -> Any:
        """Writes change(current) at the revision it read, retrying on a race; KEEP writes nothing, None removes."""
        for _ in range(WRITE_TRIES):
            entry = self.shared.get(key)
            current = value(entry)
            if current is MISSING:
                current = legacy(self.legacy) if self.legacy is not None else None
            changed = change(current)
            if changed is KEEP:
                return current
            if changed is None and current is None:
                return None
            encoded = b"" if changed is None else json.dumps(changed).encode()
            try:
                if entry is None:
                    self.shared.create(key, encoded)
                else:
                    self.shared.update(key, encoded, entry.revision)
                return changed
            except StateConflict:
                continue
        raise NamingError(f"name registry key {key} kept changing")

    def restore(self, rows: dict[str, Any]) -> None:
        for key, found in rows.items():
            self.write(key, lambda _, found=found: found, lambda _: MISSING)
