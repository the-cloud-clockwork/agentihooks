"""A hive member's Redis user writes only below its own hive key, so the inbox and the session readings of the agents
it runs live there; the controller finds them below the member each agent's execution record places it on."""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from scripts.hive import registry
from scripts.swarm.keyspace import ROOT

if TYPE_CHECKING:
    from redis import Redis

PASS = ContextVar("hive_members_pass", default=None)


def member(environ: Mapping[str, str] | None = None) -> str:
    """This process's hive member id while it talks to the store as that member, '' otherwise."""
    from scripts.swarm.store import redis_url
    from scripts.swarm_ledger import ledger_link

    env = os.environ if environ is None else environ
    own = env.get("AGENTIHOOKS_HIVE_ID")
    if not own:
        return ""
    if env.get("AGENTIHOOKS_SWARM_STORE") == "records" and not (
        env.get("AGENTIHOOKS_HIVE_REDIS_URL") or env.get("AGENTIHOOKS_SWARM_REDIS_URL")
    ):
        local = ledger_link.local_mode(env)  # pyright: ignore[reportArgumentType]
        return own if env.get("AGENTIHOOKS_HIVE_URL") and not local else ""
    return own if redis_url(env) == env.get("AGENTIHOOKS_HIVE_REDIS_URL") else ""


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
