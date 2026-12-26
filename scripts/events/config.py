import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .envelope import _count

BACKEND_ENV = "AGENTIHOOKS_BUS"
URL_ENV = "AGENTIHOOKS_BUS_URL"
CREDENTIALS_ENV = "AGENTIHOOKS_BUS_CREDENTIALS"
BIND_ENV = "AGENTIHOOKS_BUS_BIND"
SCOPED_ENV = "AGENTIHOOKS_BUS_SCOPED"
SWARMS_ENV = "AGENTIHOOKS_BUS_SWARMS"
REPLICAS_ENV = "AGENTIHOOKS_BUS_REPLICAS"
COPIED_STORES_ENV = "AGENTIHOOKS_BUS_COPIED_STORES"
COPIES = 3
OPENBAO_SCHEME = "openbao:"
CREDENTIALS_FIELD = "credentials"
INLINE_CREDENTIALS = "-----BEGIN NATS USER JWT-----"
DEFAULT_BACKEND = "memory"
ROOT_BUS_FILE = "root-bus/bus.env"
STORE_ENV = "AGENTIHOOKS_SWARM_STORE"
CREATE_ENV = "AGENTIHOOKS_SWARM_STORE_CREATE"
OLD_VOLUME_ENV = "AGENTIHOOKS_SWARM_OLD_VOLUME"
REDIS_ENVS = ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL")
NO_NATS = (
    "the swarm keeps its keys in NATS records and this process has no NATS settings; set AGENTIHOOKS_BUS=nats and "
    "AGENTIHOOKS_BUS_URL"
)
ON_REDIS = (
    "this process names a Redis for the swarm's keys, and the swarm keeps them in NATS records only. Move the keys with "
    "release 2.17.1581, the last one that carries the move command (python -m scripts.inbox.records_move), then set "
    "AGENTIHOOKS_SWARM_STORE=records"
)
SCOPED_STATE_BUCKETS = (
    "spoke-work",
    "spoke-pending",
    "hive-presence",
    "hive-executions",
    "execution-starts",
    "inbox",
)


def _positive(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class QueuePolicy:
    max_deliver: int = 5
    ack_wait_ms: int = 30_000
    backoff_ms: tuple[int, ...] = ()
    inactive_ms: int | None = None

    def __post_init__(self):
        if not _positive(self.max_deliver):
            raise ValueError("queue max deliver must be a positive integer")
        if not _positive(self.ack_wait_ms):
            raise ValueError("queue ack wait must be a positive integer")
        if not isinstance(self.backoff_ms, tuple) or not all(map(_count, self.backoff_ms)):
            raise ValueError("queue backoff must be a tuple of non negative integers")
        if len(self.backoff_ms) > self.max_deliver:
            raise ValueError(f"queue backoff has {len(self.backoff_ms)} steps for {self.max_deliver} deliveries")
        if self.inactive_ms is not None and not _positive(self.inactive_ms):
            raise ValueError("queue inactive threshold must be a positive integer")


@dataclass(frozen=True)
class BusConfig:
    backend: str = DEFAULT_BACKEND
    url: str | None = None
    dedupe_window_ms: int = 120_000
    queue: QueuePolicy = field(default_factory=QueuePolicy)
    credentials: str | None = field(default=None, repr=False)
    provision: bool = True
    scoped: bool = False
    reconnect: bool = False
    replicas: int = 1
    connect_s: float | None = None
    tls_first: bool = False
    copied: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.backend, str) or not self.backend:
            raise ValueError("bus backend must be non empty text")
        if self.url is not None and (not isinstance(self.url, str) or not self.url):
            raise ValueError("bus url must be non empty text or None")
        if not _positive(self.dedupe_window_ms):
            raise ValueError("bus dedupe window must be a positive integer")
        if not isinstance(self.queue, QueuePolicy):
            raise ValueError("bus queue must be a QueuePolicy")
        if not _positive(self.replicas):
            raise ValueError("bus replicas must be a positive integer")

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] = os.environ) -> "BusConfig":
        return cls(
            backend=environ.get(BACKEND_ENV) or DEFAULT_BACKEND,
            url=environ.get(URL_ENV) or None,
            credentials=credentials_from(environ),
            provision=environ.get(BIND_ENV) != "1",
            scoped=environ.get(SCOPED_ENV) == "1",
            replicas=int(environ.get(REPLICAS_ENV) or 1),
            copied=frozenset(environ.get(COPIED_STORES_ENV, "").replace(",", " ").split()),
        )

    def new_replicas(self, store: str) -> int:
        """The replica count a missing store is created at; one that exists is only ever raised to ``replicas``."""
        return max(self.replicas, COPIES) if store in self.copied else self.replicas

    def counts(self, store: str) -> tuple[int, int]:
        """The replica count the store is raised to when it exists, and the one it is created at."""
        return self.replicas, self.new_replicas(store)


def names_redis(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether a process names a Redis that may still hold the swarm's keys."""
    return any(environ.get(name) for name in REDIS_ENVS)


def on_records(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether a process may use the swarm's NATS records. The store setting decides; a process without one that names a
    Redis may not, and one that names none may."""
    store = environ.get(STORE_ENV)
    return store == "records" if store else not names_redis(environ)


def refuse_redis(environ: Mapping[str, str] = os.environ) -> None:
    """Refuse a process whose keys may still be in a Redis, as a store that cannot be reached, so hooks go on."""
    if not on_records(environ):
        from scripts.storage.errors import StoreGone

        raise StoreGone(ON_REDIS)


def creates_store(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether this process makes the buckets and opens the gate of a store nobody set up. Only the chart and the Compose
    stack ask for it, and never beside a Redis, which may still hold the keys."""
    return environ.get(CREATE_ENV) == "1" and on_records(environ) and not names_redis(environ)


def store_environ(environ: Mapping[str, str] = os.environ) -> Mapping[str, str]:
    """The settings the swarm's keys are opened with: the process's own, or the root hive's saved ones when it has none.
    Only the store reads them, so the process does nothing else on the bus."""
    refuse_redis(environ)
    if environ.get(BACKEND_ENV) == "nats":
        return environ
    home = Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    try:
        lines = (home / ROOT_BUS_FILE).read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return environ
    return {**environ, **{name: value for name, _, value in (line.partition("=") for line in lines) if value}}


def credentials_from(environ: Mapping[str, str]) -> str | None:
    reference = environ.get(CREDENTIALS_ENV)
    if not reference:
        return None
    if reference.startswith(INLINE_CREDENTIALS):
        return reference
    if not reference.startswith(OPENBAO_SCHEME):
        return Path(reference).read_text()
    from scripts import openbao_kv

    bao = openbao_kv.from_env(environ)
    if bao is None:
        raise ValueError(
            f"{CREDENTIALS_ENV} names an OpenBao record, so {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must be set"
        )
    record, _ = openbao_kv.read(bao, reference.removeprefix(OPENBAO_SCHEME))
    if not record.get(CREDENTIALS_FIELD):
        raise ValueError(f"the OpenBao record {reference} holds no {CREDENTIALS_FIELD}")
    return record[CREDENTIALS_FIELD]
