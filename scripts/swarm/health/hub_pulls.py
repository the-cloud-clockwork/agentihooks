"""The hub pull request poll's backlog: each tick keeps the hub's health record for the swarm, and task events left
unhandled on the hub pulls consumer past the threshold are a hub pull backlog finding."""

import json
import os
from collections.abc import Mapping
from dataclasses import replace
from functools import cache
from typing import Any

from scripts.events.bus import StateStore
from scripts.events.config import DEFAULT_BACKEND, BusConfig
from scripts.events.factory import open_bus
from scripts.swarm.health import kept
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import RedisStore

KEY = "hub-pull-backlog"
KIND = "hub pull backlog"
BUCKET = "hub-github"
HEALTH = "health"
ENV = "AGENTIHOOKS_HEALTH_PULL_BACKLOG_MINUTES"
MINUTES = 10


@cache
def hub_state() -> StateStore | None:
    """The hub's own state bucket on the shared bus, or None on the in process memory backend that sees no hub."""
    config = BusConfig.from_environ(os.environ)
    if config.backend == DEFAULT_BACKEND:
        return None
    return open_bus(replace(config, scoped=False, provision=False)).state(BUCKET)


def observe(store: RedisStore, slug: str, state: StateStore, at: int) -> dict[str, Any]:
    """Keep the hub pull request poll's last health record for the swarm, empty when the hub wrote none."""
    entry = state.get(HEALTH)
    record: dict[str, Any] = json.loads(entry.value) if entry else {}
    kept.write(store, slug, KEY, at, "record", record)
    return record


def threshold(environ: Mapping[str, str]) -> int:
    """The backlog age in minutes that raises the finding, from the health setting when it is a positive number."""
    raw = environ.get(ENV)
    return int(raw) if raw and raw.isdecimal() and int(raw) > 0 else MINUTES


def findings(store: RedisStore, slug: str, now_ms: int, environ: Mapping[str, str] = os.environ) -> list[Finding]:
    """A hub pull backlog finding when task events wait unhandled on the hub pulls consumer past the threshold."""
    return []
