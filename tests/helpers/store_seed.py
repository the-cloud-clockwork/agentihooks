"""Seeds the swarm store rows the removed legacy tick launch wrote, for tests that read them through live code."""

import json
import time
from uuid import uuid4

from scripts.swarm.store import AgentRecord, RedisStore


def count_spawn(store: RedisStore, slug: str, harness: str) -> None:
    from scripts.swarm import spawn_counts

    spawn_counts.record(store, slug, harness or "unknown", uuid4().hex, int(time.time() * 1000))


def count_claim(store: RedisStore, slug: str, task: str) -> int:
    """Counts one started life of the task and returns the lives counted so far."""
    started = sum(row["task"] == task and row["state"] == "started" for row in store.launches(slug, task))
    store.redis.hdel(store.key(slug, "pending-lives"), task)
    store.redis.hsetnx(store.key(slug, "started-lives"), task, started)
    return int(store.redis.hincrby(store.key(slug, "started-lives"), task))


def reset_claims(store: RedisStore, slug: str, task: str) -> None:
    """Forgets the task's started lives, pending life and launch failure."""
    store.cancel_pending_life(slug, task)
    store.redis.hset(store.key(slug, "started-lives"), task, 0)
    store.redis.hdel(store.key(slug, "launch-failures"), task)
    store.clear_failed_harness(slug, task)


def record_launch(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    state: str,
    error: str = "",
    after: str = "",
    head: str | None = "",
) -> None:
    """Writes the agent's launch row in the given state."""
    row = {
        "agent": agent.name,
        "task": agent.task,
        "at": agent.started_at,
        "state": state,
        "error": error,
        "pane_id": agent.pane_id,
        "after": after,
        "head": head,
    }
    store.redis.hset(store.key(slug, "launches"), agent.name, json.dumps(row))


def take_restart(store: RedisStore, slug: str, task: str) -> str:
    """Reads and clears the restart cause marked for the task."""
    cause = str(store.redis.hget(store.key(slug, "restart-causes"), task) or "")
    store.redis.hdel(store.key(slug, "restart-causes"), task)
    return cause
