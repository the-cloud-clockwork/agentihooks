"""One reap pass's agent reads: the swarm's agents listed once, then every listed agent's outage
recovery record, heartbeat and declared wait read in a few batched round trips before the pass judges any agent.

Inside ``one_pass`` the single reads of those values answer from the batch for the pass's Redis client and swarm,
pool workers under copied context included; outside a pass, or for a key the batch did not read, they read Redis.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, cast

MISSING: Any = object()


@dataclass
class _Pass:
    """What one pass listed for ``slug`` on ``store`` and the values it read for the listed agents."""

    store: Any
    slug: str
    agents: list[Any] | None = None
    redis: Any = None
    fields: dict[tuple[str, str], Any] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)
    names: dict[str, tuple[str, str]] = field(default_factory=dict)


PASS: ContextVar[_Pass | None] = ContextVar("agent_reads_pass", default=None)
LIVE: ContextVar[bool] = ContextVar("agent_reads_live", default=False)


@contextmanager
def one_pass(store: Any, slug: str) -> Generator[None]:
    """Answer the agents listing and the agent reads made inside from one batched read each for ``slug`` on ``store``."""
    token = PASS.set(_Pass(store, slug))
    try:
        yield
    finally:
        PASS.reset(token)


@contextmanager
def live() -> Generator[None]:
    """Read heartbeat and wait values from Redis inside, keeping the pass's listing, records and name resolutions."""
    token = LIVE.set(True)
    try:
        yield
    finally:
        LIVE.reset(token)


def listed(store: Any, slug: str) -> list[Any]:
    """The agents of ``slug``, read once inside ``one_pass`` for the same store and swarm."""
    found = PASS.get()
    if found is None or found.store is not store or found.slug != slug:
        return store.agents(slug)
    agents = found.agents if found.agents is not None else store.agents(slug)
    found.agents = agents
    return list(agents)


def load(store: Any, slug: str) -> None:
    """Read the values of every agent the pass listed: recovery records, then names, readings prefix,
    heartbeat and wait; nothing when the pass listed no agent."""
    found = PASS.get()
    if found is None or found.store is not store or found.slug != slug or not found.agents:
        return
    names = [agent.name for agent in found.agents]
    found.fields = _records(store, slug, names)
    found.names = resolutions(store.redis, slug, names)
    found.values = _sessions(store.redis, slug, found.names)
    found.redis = store.redis


def _records(store: Any, slug: str, names: list[str]) -> dict[tuple[str, str], Any]:
    """Each name's outage recovery record, by hash key and name, from one HMGET."""
    from scripts.swarm.resume import RECOVERY

    hashed = store.key(slug, RECOVERY)
    return {(hashed, name): value for name, value in zip(names, store.redis.hmget(hashed, names), strict=True)}


def _sessions(redis: Any, slug: str, resolved: dict[str, tuple[str, str]]) -> dict[str, Any]:
    """The heartbeat and wait value of each resolved name, by key, from one MGET."""
    from scripts.swarm import idle

    keys = [idle.key(slug, kind, name, prefix) for name, prefix in resolved.values() for kind in ("heartbeat", "wait")]
    return dict(zip(keys, redis.mget(keys)))


def resolutions(redis: Any, slug: str, names: list[str]) -> dict[str, tuple[str, str]]:
    """Each name's alias target and session readings prefix in ``slug``, as one ``idle`` read resolves it."""
    from scripts.hive import scope
    from scripts.swarm.naming import NameRegistry

    targets = cast(dict[str, str], cast(Any, NameRegistry(redis)).resolve_many(names))
    prefixes = scope.all_readings(redis, slug, list(dict.fromkeys(targets.values())))
    return {name: (target, prefixes[target]) for name, target in targets.items()}


def hget(redis: Any, key: str, name: str) -> Any:
    """Field ``name`` of hash ``key``: from this pass's batch when it read that field on ``redis``, else Redis."""
    found = _loaded(redis)
    value = found.fields.get((key, name), MISSING) if found else MISSING
    return redis.hget(key, name) if value is MISSING else value


def get(redis: Any, key: str) -> Any:
    """String ``key``: from this pass's batch when it read that key on ``redis`` outside ``live``, else Redis."""
    found = None if LIVE.get() else _loaded(redis)
    value = found.values.get(key, MISSING) if found else MISSING
    return redis.get(key) if value is MISSING else value


def resolution(redis: Any, slug: str, name: str) -> tuple[str, str] | None:
    """The alias target and readings prefix this pass resolved for ``name`` in ``slug`` on ``redis``, else None."""
    found = _loaded(redis)
    return found.names.get(name) if found and found.slug == slug else None


def _loaded(redis: Any) -> _Pass | None:
    found = PASS.get()
    return found if found is not None and found.redis is redis else None
