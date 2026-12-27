"""Puts a snapshot back into NATS records, where one step holds a limited number of changes, and keeps a restore and a
removal of one swarm apart.

The keys of a swarm that fits one step are replaced in one. Any other goes back in parts: every key is replaced whole,
and the keys the snapshot does not hold go last. The fencing document and the names follow in steps of their own, and
the last step writes the config and lists the swarm.

A restore holds a lease, and so does a removal. Each step checks and renews it, so one whose
lease is gone stores and deletes nothing more. From its first change to its last a restore leaves a mark that names its
source. One that ended part way runs again from the start; until then no tick, start or hub pass works on the swarm."""

import secrets
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from itertools import batched
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import step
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
RUNNING = "a restore or a removal of swarm {slug} is running; wait until it ends"
LOST = (
    "the restore or removal of swarm {slug} lost its lease and stopped; "
    "see what holds the swarm now before you run it again"
)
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


def refusal(store: Any, slug: str) -> str:
    """Why only a restore may change the swarm now, empty when none runs and none ended part way."""
    redis = store.redis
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


class _Lease:
    """The one restore or removal that may change a swarm now. Whoever's lease ended, or went to another, is stopped."""

    def __init__(self, store: Any, slug: str) -> None:
        from scripts.swarm.store import PREFIX

        self.redis, self.slug, self.index = store.redis, slug, f"{PREFIX}:index"
        self.key, self.holder = store.key(slug, RUNS), secrets.token_hex(8)

    def stage(self, client: Any) -> None:
        """What each step of a restore on NATS records stages first: it renews the lease, or the step stores nothing."""
        step(client, self._held, (self.key,))

    def _held(self, commands: "Commands") -> None:
        from scripts.swarm.store import SwarmError

        if commands.get(self.key) != self.holder:
            raise SwarmError(LOST.format(slug=self.slug))
        commands.set(self.key, self.holder, px=LEASE_MS)

    def drop(self, *keys: str, unlist: str = "") -> None:
        """Renews the lease and, in the same step, deletes keys and takes unlist off the list of swarms."""

        def body(commands: "Commands") -> int:
            self._held(commands)
            if keys:
                commands.delete(*keys)
            if unlist:
                commands.srem(self.index, unlist)
            return 1

        step(self.redis, body, (self.key, self.index, *keys))


@contextmanager
def _alone(store: Any, slug: str) -> Generator[_Lease, None, None]:
    """Keeps every other restore and removal of the swarm out."""
    from scripts.swarm.store import SwarmError

    lease = _Lease(store, slug)
    if not held_key.take(lease.redis, lease.key, lease.holder, LEASE_MS):
        raise SwarmError(RUNNING.format(slug=slug))
    try:
        yield lease
    finally:
        held_key.drop(lease.redis, lease.key, lease.holder)


@contextmanager
def removal(store: Any, slug: str) -> Generator[tuple[bool, Callable[..., None]], None, None]:
    """Keeps a restore out while the swarm is removed. Yields whether one left it half written, and the call that
    deletes keys for the removal and stops it when its lease is gone. The config, the list entry and that mark go last,
    so one that stopped part way can run again."""
    with _alone(store, slug) as lease:
        yield bool(store.redis.exists(store.key(slug, UNFINISHED))), lease.drop
        lease.drop(store.key(slug, "config"), store.key(slug, UNFINISHED), unlist=slug)


@contextmanager
def _step(redis: Any, hold: Hold) -> Generator[Any, None, None]:
    with redis.pipeline() as pipe:
        hold(pipe)
        yield pipe
        pipe.execute()


def run(store: Any, slug: str, state: dict[str, Any], source: str) -> None:
    from scripts.swarm import fencing, master_lock
    from scripts.swarm.store import EXPORTED_TYPES, PREFIX, SwarmError, write_back

    state = {
        **state,
        "keys": {key: entry for key, entry in state["keys"].items() if key != master_lock.key(store, slug)},
    }
    redis, config = store.redis, store.key(slug, "config")
    if config not in state["keys"] or any(entry["type"] not in EXPORTED_TYPES for entry in state["keys"].values()):
        raise SwarmError(f"the snapshot of swarm {slug} holds no config or a key of an unknown type")
    state = _learned_index_kept(store, slug, state)
    with _alone(store, slug) as lease:
        hold = lease.stage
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


def _learned_index_kept(store: Any, slug: str, state: dict[str, Any]) -> dict[str, Any]:
    """The snapshot with the seats of its learned lists, indexed there or not, as additions to the live learned index:
    a restore keeps the lists of seats newer than the snapshot, and a read finds only indexed ones."""
    index = store.memory.learned_index(slug)
    keys = {key: entry for key, entry in state["keys"].items() if key != index}
    seats = store.memory.learned_seats(slug, keys) | set(state["keys"].get(index, {"value": []})["value"])
    added = {index: sorted(seats)} if seats else {}
    return {**state, "keys": keys, "members": {**state["members"], **added}}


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
    from scripts.swarm import master_lock

    found = {*store.redis.scan_iter(match=store.key(slug, "*"), count=SCAN_PAGE)}
    found |= {store.seats.legacy_listed(slug), store.seats.exits_listed(slug), store.seats.exits_cursor(slug)}
    return found - marks(store, slug) - {master_lock.key(store, slug)}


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
