from __future__ import annotations

from scripts.swarm.store import RedisStore


def _key(store: RedisStore, slug: str) -> str:
    return store.key(slug, "deliberate-exits")


def record(store: RedisStore, slug: str, name: str, at: int) -> None:
    store.redis.hset(_key(store, slug), name, str(at))


def recorded(store: RedisStore, slug: str, name: str) -> bool:
    return bool(store.redis.hexists(_key(store, slug), name))


def recorded_many(store: RedisStore, slug: str, names: list[str]) -> set[str]:
    """The names among ``names`` whose deliberate exit is recorded, from one read."""
    if not names:
        return set()
    return {name for name, at in zip(names, store.redis.hmget(_key(store, slug), names)) if at is not None}


def take(store: RedisStore, slug: str, name: str) -> bool:
    return bool(store.redis.hdel(_key(store, slug), name))
