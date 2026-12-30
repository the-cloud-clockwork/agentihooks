"""The swarm key value stores' backend: AGENTIHOOKS_STATE_BACKEND picks Redis (the default) or the configured event bus.

A bucket named in AGENTIHOOKS_STATE_BUS_BUCKETS is on the bus whatever the global backend, in its unscoped root KV bucket.
"""

import atexit
import os
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

from .bus import StateConflict, StateRefused, StateStore
from .config import BusConfig, store_config
from .tls_first import opened

if TYPE_CHECKING:
    from .bus import Bus
    from .nats import NatsBus

WRITE_DEADLINE: ContextVar[float] = ContextVar("write_deadline", default=float("inf"))
BACKEND_ENV = "AGENTIHOOKS_STATE_BACKEND"
BUS_BUCKETS_ENV = "AGENTIHOOKS_STATE_BUS_BUCKETS"
BACKENDS = ("bus", "redis")
PINNED = ("fencing", "counters")
FLEET_BUCKETS = (
    "metrics-interval",
    "fleet-checkpoint",
    "routing",
    "names",
    "operator-words",
    "hives",
    "hive-credentials",
)


def bus_buckets(environ: Mapping[str, str] = os.environ) -> frozenset[str]:
    listed = frozenset(name.strip() for name in (environ.get(BUS_BUCKETS_ENV) or "").split(",") if name.strip())
    if pinned := sorted(listed.intersection(PINNED)):
        raise ValueError(f"{BUS_BUCKETS_ENV} cannot list {', '.join(pinned)}; those buckets stay on Redis")
    return listed


def backend(environ: Mapping[str, str] = os.environ, bucket: str | None = None) -> str:
    if bucket in bus_buckets(environ):
        return "bus"
    chosen = environ.get(BACKEND_ENV) or "redis"
    if chosen not in BACKENDS:
        raise ValueError(f"unknown state backend {chosen!r}; known: {', '.join(BACKENDS)}")
    return chosen


@lru_cache
def _root(config: BusConfig) -> "Bus":
    from .factory import open_bus

    bus = opened(config, open_bus)
    atexit.register(bus.close)
    return bus


def forget() -> None:
    """Drops the kept root connection, so the next store opened through the bucket list opens a new one."""
    _root.cache_clear()


def after_fork(drop: Callable[[], None]) -> None:
    """Has a forked child stop using what it inherited, since the thread that runs a connection stays with its parent.

    The live path is the child of ``scripts.init_agent._detach``: when its launch failed, ``launch_admission.finish``
    gives the slot back through the store. Hooks detach into a fresh interpreter, which inherits no connection.
    """
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=drop)


after_fork(forget)


def _listed(bucket: str, env: Mapping[str, str]) -> StateStore:
    config = store_config(env)
    bus = _root(replace(config, scoped=False))
    if config.backend != "nats":
        return bus.state(bucket)
    return cast("NatsBus", bus).state(bucket, fleet=True)


def open_state(bucket: str, environ: Mapping[str, str] | None = None) -> StateStore:
    env = os.environ if environ is None else environ
    if bucket in bus_buckets(env):
        return _listed(bucket, env)
    if backend(env) == "bus":
        from .factory import open_bus

        return opened(store_config(env), open_bus).state(bucket)
    from scripts.swarm.store import redis_client

    from .redis_state import RedisStateStore

    return RedisStateStore(redis_client() if environ is None else redis_client(environ), bucket)


def for_store(store: Any, bucket: str, environ: Mapping[str, str] | None = None) -> StateStore:
    env = os.environ if environ is None else environ
    if backend(env, bucket) == "redis":
        from .redis_state import RedisStateStore

        return RedisStateStore(store.redis, bucket)
    return open_state(bucket, env)


def _backends(environ: Mapping[str, str]) -> tuple[str, ...]:
    """The backends a call with no bucket may reach: the global one, and the bus too while any bucket is listed."""
    chosen = backend(environ)
    return ("redis", "bus") if chosen == "redis" and bus_buckets(environ) else (chosen,)


def _merged(groups: list[tuple[type[BaseException], ...]]) -> tuple[type[BaseException], ...]:
    return tuple(dict.fromkeys(error for group in groups for error in group))


def _unavailable(chosen: str) -> tuple[type[BaseException], ...]:
    if chosen == "bus":
        try:
            from nats.errors import Error
        except ModuleNotFoundError:
            return (ModuleNotFoundError, OSError, RuntimeError, StateConflict)
        return (Error, OSError, RuntimeError, StateConflict)
    from scripts.storage.errors import StoreError

    return (StoreError, OSError, StateConflict)


def unavailable(environ: Mapping[str, str] = os.environ) -> tuple[type[BaseException], ...]:
    return _merged([_unavailable(chosen) for chosen in _backends(environ)])


def _unanswered(chosen: str) -> tuple[type[BaseException], ...]:
    if chosen == "bus":
        try:
            from nats.errors import ConnectionClosedError, NoServersError
            from nats.errors import TimeoutError as BusTimeout
        except ModuleNotFoundError:
            return (ModuleNotFoundError, OSError)
        return (ConnectionClosedError, NoServersError, BusTimeout, OSError)
    from scripts.storage.errors import StoreGone, StoreSilent

    return (StoreGone, StoreSilent, OSError)


def unanswered(environ: Mapping[str, str] = os.environ) -> tuple[type[BaseException], ...]:
    """The errors that mean the state store refused the call or never answered it."""
    return _merged([_unanswered(chosen) for chosen in _backends(environ)])


def _refused(chosen: str) -> tuple[type[BaseException], ...]:
    if chosen == "bus":
        try:
            from nats.errors import AuthorizationError
        except ModuleNotFoundError:
            return ()
        return (AuthorizationError,)
    from scripts.storage.errors import LoginMalformed, LoginRefused, NotPermitted

    return (LoginRefused, LoginMalformed, NotPermitted)


def refused(environ: Mapping[str, str] = os.environ) -> tuple[type[BaseException], ...]:
    """The errors that mean the state store refused the caller's credential, which no later call can clear.

    A listed bucket's grant refusal is one of them; only a store opened through the bucket list raises it.
    """
    listed = (StateRefused,) if bus_buckets(environ) else ()
    return _merged([*(_refused(chosen) for chosen in _backends(environ)), listed])
