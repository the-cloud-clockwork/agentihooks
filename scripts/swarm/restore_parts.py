"""Puts a snapshot back in parts when the swarm's keys live in NATS records, where one step holds a limited number of
changes. On Redis a restore is one transaction and nothing here runs.

Every key is replaced whole. The keys the snapshot does not hold go last, and the last part writes the config and lists
the swarm. A restore holds a lease while it runs. One that ended part way leaves a mark that names its source, and runs
again from the start; until then only a restore or a removal may change the swarm."""

import secrets
from collections.abc import Callable
from itertools import batched
from typing import TYPE_CHECKING, Any

from scripts.swarm import held_key

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore

KEYS_AT_ONCE = 400
ONE_STEP = 900
SET_RECORDS = 257
LEASE_MS = 300_000
RUNS, UNFINISHED = "restore-runs", "restore-unfinished"
MARKS = (RUNS, UNFINISHED)
RUNNING = "a restore of swarm {slug} is running; wait until it ends"
HALF = "a restore of swarm {slug} ended part way; run agentihooks swarm {slug} restore{source} again"


def on_records(client: Any) -> bool:
    side = getattr(client, "on_records", None)
    return side is not None and bool(side())


def refusal(store: "RedisStore", slug: str) -> str:
    """Why only a restore may change the swarm now, empty when none runs and none ended part way."""
    redis: Any = store.redis
    if not on_records(redis):
        return ""
    if redis.exists(store.key(slug, RUNS)):
        return RUNNING.format(slug=slug)
    source = redis.get(store.key(slug, UNFINISHED))
    return "" if source is None else HALF.format(slug=slug, source=source and f" --from {source}")


def check(store: "RedisStore", slug: str) -> None:
    from scripts.swarm.store import SwarmError

    if refused := refusal(store, slug):
        raise SwarmError(refused)


def ended_part_way(store: "RedisStore", slug: str) -> bool:
    """Whether a restore left the swarm half written, so that a removal needs no config; refuses while one runs."""
    from scripts.swarm.store import SwarmError

    refused = refusal(store, slug)
    if refused == RUNNING.format(slug=slug):
        raise SwarmError(refused)
    return bool(refused)


def needed(store: "RedisStore", slug: str, state: dict[str, Any]) -> bool:
    """Whether the snapshot has to go back in parts: on records, when it does not fit one step or a restore in parts ran
    or runs."""
    redis: Any = store.redis
    if not on_records(redis):
        return False
    keys = {*redis.scan_iter(match=store.key(slug, "*")), *state["keys"]}
    shared = [*state["members"].values(), *state.get("endings", {}).values()]
    changes = len(keys) + sum(min(len(found), SET_RECORDS) for found in shared)
    return changes > ONE_STEP or bool(refusal(store, slug))


def run(store: "RedisStore", slug: str, state: dict[str, Any], source: str) -> None:
    from scripts.swarm.store import _WRITE, PREFIX, SwarmError

    redis: Any = store.redis
    config, index = store.key(slug, "config"), f"{PREFIX}:index"
    if config not in state["keys"] or any(entry["type"] not in _WRITE for entry in state["keys"].values()):
        raise SwarmError(f"the snapshot of swarm {slug} holds no config or a key of an unknown type")
    runs, unfinished, holder = store.key(slug, RUNS), store.key(slug, UNFINISHED), secrets.token_hex(8)

    def hold() -> None:
        if not held_key.take(redis, runs, holder, LEASE_MS):
            raise SwarmError(RUNNING.format(slug=slug))

    hold()
    try:
        redis.set(unfinished, source)
        if redis.exists(config):
            redis.hset(config, "state", "paused")
        _write(store, slug, state, hold)
        _drop_the_rest(store, slug, state, hold)
        hold()
        with redis.pipeline() as pipe:
            pipe.delete(config)
            _WRITE["hash"](pipe, config, state["keys"][config]["value"])
            pipe.sadd(index, slug)
            pipe.delete(unfinished)
            pipe.execute()
        store.ensure_code(slug)
    finally:
        held_key.drop(redis, runs, holder)


def _write(store: "RedisStore", slug: str, state: dict[str, Any], hold: Callable[[], None]) -> None:
    """Everything the snapshot holds but the config and the swarm's place in the index, which the last part writes."""
    from scripts.swarm import fencing
    from scripts.swarm.store import _WRITE, PREFIX

    redis: Any = store.redis
    last = (store.key(slug, "config"), f"{PREFIX}:index")
    entries = [(key, entry) for key, entry in state["keys"].items() if key not in last]
    for part in batched(entries, KEYS_AT_ONCE):
        hold()
        with redis.pipeline() as pipe:
            for key, entry in part:
                pipe.delete(key)
                _WRITE[entry["type"]](pipe, key, entry["value"])
                if entry["ttl_ms"] > 0:
                    pipe.pexpire(key, entry["ttl_ms"])
            pipe.execute()
    for key, found in state["members"].items():
        for members in batched(found if key not in last else (), KEYS_AT_ONCE):
            hold()
            redis.sadd(key, *members)
    for key, ends in state.get("endings", {}).items():
        for some in batched(ends.items(), KEYS_AT_ONCE):
            hold()
            redis.zadd(key, dict(some))
    fencing.replace(store, slug, state.get("fencing"), hold)
    hold()
    store.names.names_state.restore(state.get("names", {}))


def _drop_the_rest(store: "RedisStore", slug: str, state: dict[str, Any], hold: Callable[[], None]) -> None:
    """The swarm's keys the snapshot does not hold."""
    redis: Any = store.redis
    found = [*redis.scan_iter(match=store.key(slug, "*"))]
    found += [store.seats.legacy_listed(slug), store.seats.exits_listed(slug), store.memory.learned_listed(slug)]
    marks = {store.key(slug, mark) for mark in MARKS}
    for part in batched([key for key in found if key not in state["keys"] and key not in marks], KEYS_AT_ONCE):
        hold()
        redis.delete(*part)
