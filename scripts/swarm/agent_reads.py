"""One reap pass's agent reads: the swarm's agents listed once, then every listed agent's outage recovery record,
heartbeat, declared wait and last operator prompt, and the report of each hive they name, read in a few batched
round trips before the pass judges any agent.

Inside ``one_pass`` the single reads of those values answer from the batch for the pass's Redis client and swarm,
pool workers under copied context included; outside a pass, inside ``live``, or for a key the batch did not read,
they read Redis. The batch may keep an agent; a branch that ends one decides again inside ``live``, because a beat,
wait, prompt, recovery or report can land after the load.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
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


@dataclass
class _Listing:
    """Rows one status run read; ``lock`` holds a second reader until the first is done."""

    lock: Any = field(default_factory=Lock)
    rows: list[Any] | None = None


LISTINGS: ContextVar[dict[tuple[Any, str, str], _Listing] | None] = ContextVar("agent_listings", default=None)


@contextmanager
def one_listing() -> Generator[None]:
    """Read the agents, launches and launch check reports of each swarm once per store client until the block ends, for
    a run that only shows them."""
    token = LISTINGS.set({})
    try:
        yield
    finally:
        LISTINGS.reset(token)


def shared(redis: Any, slug: str, read: Callable[[], list[Any]], kind: str = "agents") -> list[Any]:
    """The rows of ``kind`` that ``read`` gives for ``slug``, read once inside ``one_listing``; a read that fails is
    not kept."""
    kept = LISTINGS.get()
    if kept is None:
        return read()
    listing = kept.setdefault((redis, slug, kind), _Listing())
    with listing.lock:
        if listing.rows is None:
            listing.rows = read()
        return list(listing.rows)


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
    """Answer every single read made inside from Redis, past the pass's batch."""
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


def relist() -> None:
    """Drop the pass's listing, so the next ``listed`` reads the agents again."""
    if (found := PASS.get()) is not None:
        found.agents = None


def load(store: Any, slug: str) -> None:
    """Read the values of every agent the pass listed: recovery records, then names, readings prefix, and last the
    session values and hive reports; nothing when the pass listed no agent."""
    found = PASS.get()
    if found is None or found.store is not store or found.slug != slug or not found.agents:
        return
    names = [agent.name for agent in found.agents]
    found.fields = _records(store, slug, names)
    found.names = resolutions(store.redis, slug, names)
    found.values = _strings(store.redis, _session_keys(slug, found.names) + _report_keys(found.agents))
    found.redis = store.redis


def _records(store: Any, slug: str, names: list[str]) -> dict[tuple[str, str], Any]:
    """Each name's outage recovery record, by hash key and name, from one HMGET."""
    from scripts.swarm.resume import RECOVERY

    hashed = store.key(slug, RECOVERY)
    return {(hashed, name): value for name, value in zip(names, store.redis.hmget(hashed, names), strict=True)}


def _session_keys(slug: str, resolved: dict[str, tuple[str, str]]) -> list[str]:
    """The heartbeat, wait and operator prompt key of each resolved name."""
    from scripts.swarm import idle

    kinds = ("heartbeat", "wait", "prompt")
    return [idle.key(slug, kind, name, prefix) for name, prefix in resolved.values() for kind in kinds]


def _report_keys(agents: list[Any]) -> list[str]:
    """The report key of each other hive ``agents`` run on or were admitted to."""
    from scripts.hive import reports

    hives = {hive for agent in agents for hive in (reports.host(agent), agent.hive) if hive}
    return [reports.key(hive) for hive in sorted(hives)]


def _strings(redis: Any, keys: list[str]) -> dict[str, Any]:
    """The value of each of ``keys``, from one MGET."""
    return dict(zip(keys, redis.mget(keys), strict=True))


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
    """String ``key``: from this pass's batch when it read that key on ``redis``, else Redis."""
    found = _loaded(redis)
    value = found.values.get(key, MISSING) if found else MISSING
    return redis.get(key) if value is MISSING else value


def resolution(redis: Any, slug: str, name: str) -> tuple[str, str] | None:
    """The alias target and readings prefix this pass resolved for ``name`` in ``slug`` on ``redis``, else None."""
    found = _loaded(redis)
    return found.names.get(name) if found and found.slug == slug else None


def _loaded(redis: Any) -> _Pass | None:
    found = None if LIVE.get() else PASS.get()
    return found if found is not None and found.redis is redis else None
