"""A hive member's login writes only below its own hive key, so the inbox and the session readings of the agents
it runs live there; the controller finds them below the member each agent's execution record places it on."""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from importlib import import_module
from typing import TYPE_CHECKING, Any

from scripts.hive import registry
from scripts.swarm.keyspace import ROOT

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.store import AgentRecord

PASS = ContextVar("hive_members_pass", default=None)


def member(environ: Mapping[str, str] | None = None) -> str:
    """This process's hive member id while it talks to the store as that member, '' otherwise. A hive.env saved before
    members lost their Redis login still names one."""
    env = os.environ if environ is None else environ
    own = env.get("AGENTIHOOKS_HIVE_ID")
    ledger_link: Any = import_module("scripts.swarm_ledger.ledger_link")
    joined_as = env.get("AGENTIHOOKS_HIVE_URL") or env.get("AGENTIHOOKS_HIVE_REDIS_URL")
    return own if own and joined_as and not ledger_link.local_mode(env) else ""


def root(world: str) -> str:
    return registry.key(world) if world else ROOT


def placement(redis: "StoreClient", slug: str, name: str) -> str:
    """The hive name is placed on, found by this process or not; a missing host projection uses the legacy registry."""
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    placed = redis.hget(store.key(slug, "hosts"), name) if _projected() else None
    return store.execution_registry.hive(slug, name) if placed is None else placed


def host(redis: "StoreClient", slug: str, name: str) -> str:
    """The joined member that runs name."""
    hosts = joined(redis)
    if not hosts:
        return ""
    placed = placement(redis, slug, name)
    return placed if placed in hosts else ""


def hosts(redis: "StoreClient", slug: str, names: list[str]) -> dict[str, str]:
    """``host`` of each of ``names``, with the host projection read in one call."""
    from scripts.swarm import hash_pages
    from scripts.swarm.store import RedisStore

    found = joined(redis)
    if not found:
        return dict.fromkeys(names, "")
    store = RedisStore(redis)
    placed = hash_pages.picked(redis, store.key(slug, "hosts"), names) if _projected() else {}
    for name in names:
        if name not in placed:
            placed[name] = store.execution_registry.hive(slug, name)
    return {name: placed[name] if placed[name] in found else "" for name in names}


def _projected() -> bool:
    return os.getenv("SWARM_HOST_PROJECTION_ENABLED", "true").strip().lower() not in {"false", "0", "no", "off"}


def joined(redis: "StoreClient") -> list[str]:
    """The members whose keys this process may find agents below: itself for a member, every joined one otherwise."""
    own = member()
    return [own] if own else members(redis)


def members(redis: "StoreClient") -> list[str]:
    """The hives in the index that joined as members; a member's own login cannot read the member records."""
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


def readings(redis: "StoreClient", slug: str, name: str) -> str:
    """The key prefix of name's session readings in slug."""
    return f"{root(member() or host(redis, slug, name))}:swarm"


def all_readings(redis: "StoreClient", slug: str, names: list[str]) -> dict[str, str]:
    """``readings`` of each of ``names``, with their hosts read in one call."""
    own = member()
    placed = dict.fromkeys(names, own) if own else hosts(redis, slug, names)
    return {name: f"{root(placed[name])}:swarm" for name in names}


def found_here(redis: "StoreClient", slug: str, agents: "list[AgentRecord]") -> "list[AgentRecord]":
    """Those of ``agents`` whose session readings this process finds: every one, or for a member those it runs."""
    own = member()
    if not own:
        return agents
    placed = hosts(redis, slug, [agent.name for agent in agents])
    return [agent for agent in agents if placed[agent.name] == own]
