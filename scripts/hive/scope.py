"""A hive member's Redis user writes only below its own hive key, so the inbox and the session readings of the agents
it runs live there; the controller finds them below the member each agent's execution record places it on."""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, cast

from scripts.hive import registry
from scripts.swarm.keyspace import ROOT

if TYPE_CHECKING:
    from redis import Redis

PASS = ContextVar("hive_members_pass", default=None)


def member(environ: Mapping[str, str] | None = None) -> str:
    """This process's hive member id while it talks Redis as that member, '' otherwise."""
    from scripts.swarm.store import redis_url

    env = os.environ if environ is None else environ
    own = env.get("AGENTIHOOKS_HIVE_ID")
    return own if own and redis_url(env) == env.get("AGENTIHOOKS_HIVE_REDIS_URL") else ""


def root(world: str) -> str:
    return registry.key(world) if world else ROOT


def host(redis: "Redis", slug: str, name: str) -> str:
    """The joined member that runs name; a missing host projection uses the legacy registry."""
    from scripts.swarm.store import RedisStore

    hosts = joined(redis)
    if not hosts:
        return ""
    store = RedisStore(redis)
    placed = (
        redis.hget(store.key(slug, "hosts"), name)
        if os.getenv("SWARM_HOST_PROJECTION_ENABLED", "true").strip().lower() not in {"false", "0", "no", "off"}
        else None
    )
    if placed is None:
        placed = store.execution_registry.hive(slug, name)
    return placed if placed in hosts else ""


def host_many(redis: Any, slug: str, names: list[str]) -> dict[str, str]:
    from scripts.swarm import fencing
    from scripts.swarm.store import RedisStore

    if not names:
        return {}
    hosts = joined(redis)
    if not hosts:
        return dict.fromkeys(names, "")
    store = RedisStore(redis)
    placed = (
        dict(zip(names, redis.hmget(store.key(slug, "hosts"), names)))
        if os.getenv("SWARM_HOST_PROJECTION_ENABLED", "true").strip().lower() not in {"false", "0", "no", "off"}
        else dict.fromkeys(names)
    )
    missing = [name for name in names if placed[name] is None]
    if missing:
        listed = store.listed(slug)
        loaded = fencing.records(store, slug).sections(slug, ("by-name", "executions"))
        for name in missing:
            head = loaded["by-name"].get(name)
            row = loaded["executions"].get(cast(str, head.value)) if head is not None else None
            hive = cast(dict[str, Any], row.value).get("hive") if row is not None and name in listed else None
            placed[name] = hive if isinstance(hive, str) else ""
    return {name: world if world in hosts else "" for name, world in placed.items()}


def joined(redis: "Redis") -> list[str]:
    """The members whose keys this process may find agents below: itself for a member, every joined one otherwise."""
    own = member()
    return [own] if own else members(redis)


def members(redis: "Redis") -> list[str]:
    """The hives in the index that joined as members; a member's own Redis user cannot read the member records."""
    from scripts.hive import auth

    memo = PASS.get()
    if memo is None:
        return sorted(auth.members(redis))
    if redis not in memo:
        memo[redis] = sorted(auth.members(redis))
    return memo[redis]


@contextmanager
def one_pass() -> Iterator[None]:
    """Reads the member records once per Redis client until the block ends."""
    token = PASS.set({})
    try:
        yield
    finally:
        PASS.reset(token)


def readings(redis: "Redis", slug: str, name: str) -> str:
    """The key prefix of name's session readings in slug."""
    return f"{root(member() or host(redis, slug, name))}:swarm"
