"""Puts a snapshot back when the swarm's keys live in NATS records, where one step holds a limited number of changes. On
Redis a restore is one transaction and nothing here runs.

The keys of a swarm that fits one step are replaced in one. Any other goes back in parts: every key is replaced whole,
and the keys the snapshot does not hold go last. The fencing document and the names follow in steps of their own, and
the last step writes the config and lists the swarm.

A restore holds a lease, and so does a removal. Each step of a restore checks and renews it, so one whose lease is gone
stores nothing more. From its first change to its last a restore leaves a mark that names its source. One that ended
part way runs again from the start; until then only a restore or a removal may change the swarm."""

import secrets
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from itertools import batched
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import Script
from scripts.inbox.seats import SCAN_PAGE
from scripts.swarm import held_key

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

KEYS_AT_ONCE = 400
ONE_STEP = 900
SET_RECORDS = 257
LEASE_MS = 300_000
PASS_WAIT_S = 180.0
PAUSE_S = 1.0
RUNS, UNFINISHED = "restore-runs", "restore-unfinished"
NOT_ON_REDIS = "return redis.error_reply('a restore checks its lease only on NATS records')"
RUNNING = "a restore or a removal of swarm {slug} is running; wait until it ends"
LOST = "the restore of swarm {slug} lost its lease and stopped; see what holds the swarm now before you run it again"
TICKING = "a tick of swarm {slug} is still running; run the restore again when it ended"
HALF = (
    "a restore of swarm {slug} ended part way; run agentihooks swarm {slug} restore{source} again, "
    "or clear the swarm with agentihooks swarm {slug} remove"
)
KEPT = (
    "seat memory",
    "inbox mail",
    "used agent names",
    "the fencing epoch",
    "archived executions kept as single records",
    "snapshot files",
    "the ledger",
)
Hold = Callable[[Any], object]


def on_records(client: Any) -> bool:
    side = getattr(client, "on_records", None)
    return side is not None and bool(side())


def refusal(store: Any, slug: str) -> str:
    """Why only a restore may change the swarm now, empty when none runs and none ended part way."""
    redis = store.redis
    if not on_records(redis):
        return ""
    if redis.exists(store.key(slug, RUNS)):
        return RUNNING.format(slug=slug)
    source = redis.get(store.key(slug, UNFINISHED))
    return "" if source is None else HALF.format(slug=slug, source=source and f" --from {source}")


def check(store: Any, slug: str) -> None:
    from scripts.swarm.store import SwarmError

    if refused := refusal(store, slug):
        raise SwarmError(refused)


def marks(store: Any, slug: str) -> set[str]:
    return {store.key(slug, RUNS), store.key(slug, UNFINISHED)}


@contextmanager
def _alone(store: Any, slug: str) -> Generator[Hold, None, None]:
    """Keeps every other restore and removal of the swarm out. Yields what each step of a restore stages first: it
    renews the lease, and stores nothing when the lease ended or another holds it."""
    from scripts.swarm.store import SwarmError

    redis, key, holder = store.redis, store.key(slug, RUNS), secrets.token_hex(8)

    def held(commands: "Commands") -> None:
        if commands.get(key) != holder:
            raise SwarmError(LOST.format(slug=slug))
        commands.set(key, holder, px=LEASE_MS)

    if not held_key.take(redis, key, holder, LEASE_MS):
        raise SwarmError(RUNNING.format(slug=slug))
    try:
        yield lambda client: client.run_step(held, Script(NOT_ON_REDIS, (key,)))
    finally:
        held_key.drop(redis, key, holder)


@contextmanager
def removal(store: Any, slug: str) -> Generator[bool, None, None]:
    """Keeps a restore out while the swarm is removed. Yields whether one left it half written; that mark goes last."""
    if not on_records(store.redis):
        yield False
        return
    with _alone(store, slug):
        yield bool(store.redis.exists(store.key(slug, UNFINISHED)))
        store.redis.delete(store.key(slug, UNFINISHED))


@contextmanager
def _step(redis: Any, hold: Hold) -> Generator[Any, None, None]:
    with redis.pipeline() as pipe:
        hold(pipe)
        yield pipe
        pipe.execute()


def run(store: Any, slug: str, state: dict[str, Any], source: str) -> None:
    from scripts.swarm import fencing
    from scripts.swarm.store import EXPORTED_TYPES, PREFIX, SwarmError, write_back

    redis, config = store.redis, store.key(slug, "config")
    if config not in state["keys"] or any(entry["type"] not in EXPORTED_TYPES for entry in state["keys"].values()):
        raise SwarmError(f"the snapshot of swarm {slug} holds no config or a key of an unknown type")
    with _alone(store, slug) as hold:
        _wait_for_the_tick(store, slug)
        at_once = _fits_one_step(store, slug, state)
        (_write_at_once if at_once else _write_in_parts)(store, slug, state, source, hold)
        fencing.replace(store, slug, state.get("fencing"), hold)
        for some in batched(state.get("names", {}).items(), KEYS_AT_ONCE):
            hold(redis)
            store.names.names_state.restore(dict(some))
        if not at_once:
            _drop_the_rest(store, slug, state, hold)
        with _step(redis, hold) as pipe:
            pipe.delete(config)
            write_back(pipe, config, state["keys"][config])
            pipe.sadd(f"{PREFIX}:index", slug)
            pipe.delete(store.key(slug, UNFINISHED))
        store.ensure_code(slug)


def _wait_for_the_tick(store: Any, slug: str) -> None:
    """A tick that began before the lease was taken ends first; one that begins after it leaves the swarm alone."""
    from scripts.swarm import controller
    from scripts.swarm.store import SwarmError

    stop = time.monotonic() + PASS_WAIT_S
    while controller.ticking(store, slug):
        if time.monotonic() > stop:
            raise SwarmError(TICKING.format(slug=slug))
        time.sleep(PAUSE_S)


def _old_keys(store: Any, slug: str) -> set[str]:
    found = {*store.redis.scan_iter(match=store.key(slug, "*"), count=SCAN_PAGE)}
    found |= {store.seats.legacy_listed(slug), store.seats.exits_listed(slug), store.memory.learned_listed(slug)}
    return found - marks(store, slug)


def _fits_one_step(store: Any, slug: str, state: dict[str, Any]) -> bool:
    shared = [*state["members"].values(), *state.get("endings", {}).values()]
    changes = len(_old_keys(store, slug) | state["keys"].keys())
    return changes + sum(min(len(found), SET_RECORDS) for found in shared) <= ONE_STEP


def _write_at_once(store: Any, slug: str, state: dict[str, Any], source: str, hold: Hold) -> None:
    from scripts.swarm.store import write_back

    with _step(store.redis, hold) as pipe:
        pipe.set(store.key(slug, UNFINISHED), source)
        pipe.delete(*(_old_keys(store, slug) | state["keys"].keys()))
        for key, entry in state["keys"].items():
            write_back(pipe, key, entry)
        for key, found in state["members"].items():
            pipe.sadd(key, *found)
        for key, ends in state.get("endings", {}).items():
            if ends:
                pipe.zadd(key, ends)
        pipe.hset(store.key(slug, "config"), "state", "paused")


def _write_in_parts(store: Any, slug: str, state: dict[str, Any], source: str, hold: Hold) -> None:
    """Everything the snapshot holds but the config and the swarm's place in the index, which the last step writes."""
    from scripts.swarm.store import PREFIX, write_back

    redis, config = store.redis, store.key(slug, "config")
    known = redis.exists(config)
    with _step(redis, hold) as pipe:
        pipe.set(store.key(slug, UNFINISHED), source)
        if known:
            pipe.hset(config, "state", "paused")
    last = (config, f"{PREFIX}:index")
    entries = [(key, entry) for key, entry in state["keys"].items() if key not in last]
    for part in batched(entries, KEYS_AT_ONCE):
        with _step(redis, hold) as pipe:
            for key, entry in part:
                pipe.delete(key)
                write_back(pipe, key, entry)
    for key, found in state["members"].items():
        for members in batched(found if key not in last else (), KEYS_AT_ONCE):
            with _step(redis, hold) as pipe:
                pipe.sadd(key, *members)
    for key, ends in state.get("endings", {}).items():
        for some in batched(ends.items(), KEYS_AT_ONCE):
            with _step(redis, hold) as pipe:
                pipe.zadd(key, dict(some))


def _drop_the_rest(store: Any, slug: str, state: dict[str, Any], hold: Hold) -> None:
    """The swarm's keys the snapshot does not hold."""
    for part in batched(sorted(_old_keys(store, slug) - state["keys"].keys()), KEYS_AT_ONCE):
        with _step(store.redis, hold) as pipe:
            pipe.delete(*part)
