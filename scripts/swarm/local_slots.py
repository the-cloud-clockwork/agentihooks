import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from scripts import seat_priority
from scripts.swarm import agent_lists, hash_pages, lease
from scripts.swarm.store import MASTER, PREFIX, SLAVE, AgentRecord, RedisStore
from scripts.swarm_v2.runtime.base import LOCAL

PENDING_MS = 300000
STARTING = "starting"
Records = dict[str, tuple[str, AgentRecord]]


@dataclass(frozen=True)
class Budget:
    key: str
    name: str
    maximum: int
    members: frozenset[str]


@dataclass(frozen=True)
class Successor:
    machine: str
    slug: str
    name: str
    maximum: int
    predecessor: str = ""
    budgets: tuple[Budget, ...] = ()
    receipts: dict[tuple[str, str], tuple[str | None, int]] = field(default_factory=dict, compare=False)
    priority: seat_priority.Request | None = field(default=None, kw_only=True)
    remember_wait: bool = field(default=True, kw_only=True)

    @property
    def identity(self) -> seat_priority.Request:
        return self.priority or seat_priority.Request(f"{self.slug}/{self.name}")


@dataclass
class PassCache:
    """One placement pass's reads, each made once and shared by every launch thread of that pass."""

    values: dict[tuple[Any, ...], Any] = field(default_factory=dict[tuple[Any, ...], Any])
    lock: threading.Lock = field(default_factory=threading.Lock)

    def once(self, read: Callable[..., Any], *args: Any) -> Any:
        """Return the pass's result of read on args, calling it only when no thread of the pass has yet."""
        with self.lock:
            if (read, *args) not in self.values:
                self.values[read, *args] = read(*args)
            return self.values[read, *args]


def key(machine: str) -> str:
    return f"{PREFIX}:local-slots:{machine}"


def held(store: RedisStore, machine: str, slug: str, task: str, cache: PassCache | None = None) -> int:
    return len(
        _held(store, hash_pages.fields(store.redis, key(machine)), f"{slug}/{task}", lease.now_ms(store), cache)[0]
    )


def running(store: RedisStore, slug: str, task: str, cache: PassCache | None = None) -> int:
    return len(_workers(_records(store, cache), f"{slug}/{task}", cache))


def occupancy(store: RedisStore, machine: str) -> tuple[int, int]:
    running = len(_workers(_records(store), None))
    held, _ = _held(store, hash_pages.fields(store.redis, key(machine)), None, lease.now_ms(store))
    return running, len(held)


def uncapped(machine: str, lane: str) -> bool:
    from scripts.swarm import readiness

    return machine == readiness.ROOT and lane in (MASTER, SLAVE)


def maximum(store: RedisStore, slug: str, ceiling: int, lane: str = "") -> int:
    from scripts.hive import registry
    from scripts.swarm.commands import hive_id

    if uncapped(hive_id(), lane):
        return ceiling
    hive = registry.show(store.redis, hive_id())
    bound = min(ceiling, store.config(slug).local_max_agents)
    cap = cast(int | None, hive["max_agents"]) if hive is not None else None
    return bound if cap is None else min(bound, cap)


def workstation_bound(
    store: RedisStore, machine: str, lane: str, bound: int, running: int, reading: dict[str, Any] | None
) -> int:
    from scripts.hive import ceiling, registry, reports
    from scripts.swarm import readiness

    hive = registry.show(store.redis, machine)
    if machine != readiness.ROOT or lane in (MASTER, SLAVE) or hive is None:
        return bound
    top = ceiling.ceiling(hive["max_agents"], reading)
    if top is None:
        return bound
    outside = max(0, reports.sessions_on(store, machine, reading) - running)
    return min(bound, max(0, top - outside))


def claim(
    store: RedisStore,
    machine: str,
    slug: str,
    task: str,
    name: str | seat_priority.Request,
    local_max: int,
    cache: PassCache | None = None,
) -> int:
    from scripts.storage.errors import Changed

    identity = (
        name
        if isinstance(name, seat_priority.Request)
        else seat_priority.Request(f"{slug}/{name}", owner=f"{slug}/{task}")
    )
    name = identity.member.rsplit("/", 1)[-1]
    resource = f"slots:{machine}"
    while True:
        with store.redis.pipeline() as pipe:
            try:
                pipe.watch(key(machine), seat_priority.key(resource))
                now = lease.now_ms(store)
                taken, settled = _held(store, hash_pages.fields(pipe, key(machine)), f"{slug}/{task}", now, cache)
                taken = [held for held in taken if held not in (name, f"{slug}/{name}")]
                decision = seat_priority.check(
                    store.redis, identity, seat_priority.Room(resource, local_max, len(taken))
                )
                if not decision.allowed:
                    _journal(slug, machine, task, name, local_max, taken)
                    return max(local_max, len(taken))
                pipe.multi()
                if settled:
                    pipe.hdel(key(machine), *settled)
                pipe.hset(key(machine), f"{slug}/{name}", now)
                pipe.execute()
                _journal(slug, machine, task, name, local_max, taken)
                return len(taken)
            except Changed:
                continue


def _journal(slug: str, machine: str, task: str, name: str, local_max: int, taken: list[str]) -> None:
    print(
        f"{slug}: local slot claim {name} for {task} on {machine} counted {len(taken)} of {local_max}: "
        + ", ".join(sorted(taken)),
        flush=True,
    )


def occupants(store: RedisStore, machine: str) -> set[str]:
    taken, _ = _held(store, hash_pages.fields(getattr(store, "redis"), key(machine)), None, lease.now_ms(store))
    return {name.split("/", 1)[-1] for name in taken}


def _budget_room(pipe: Any, budget: Budget, request: Successor, now: int) -> list[str]:
    pending = hash_pages.fields(pipe, budget.key)
    settled = [name for name, at in pending.items() if name in budget.members or now - int(at) >= PENDING_MS]
    counted = set(budget.members) | (set(pending) - set(settled))
    counted.discard(request.predecessor)
    if len(counted) >= budget.maximum:
        raise RuntimeError(f"{budget.name} cap: {len(counted)} of {budget.maximum} agents")
    return settled


def _successor_receipts(pipe: Any, request: Successor, now: int) -> dict[tuple[str, str], tuple[str | None, int]]:
    fields = [(key(request.machine), f"{request.slug}/{request.name}")]
    fields.extend((budget.key, request.name) for budget in request.budgets)
    receipts = {}
    for bucket, name in fields:
        previous = pipe.hget(bucket, name)
        receipts[bucket, name] = (previous, max(now, int(previous or 0) + 1))
    return receipts


def claim_successor(store: RedisStore, request: Successor, *, dry_run: bool = False) -> int:
    from scripts.storage.errors import Changed

    resource = f"slots:{request.machine}"
    while True:
        with getattr(store, "redis").pipeline() as pipe:
            try:
                pipe.watch(
                    key(request.machine), seat_priority.key(resource), *(budget.key for budget in request.budgets)
                )
                now = lease.now_ms(store)
                budgets = [(budget, _budget_room(pipe, budget, request, now)) for budget in request.budgets]
                taken, settled = _held(store, hash_pages.fields(pipe, key(request.machine)), None, now)
                names = {name.split("/", 1)[-1] for name in taken}
                names.discard(request.predecessor)
                decision = seat_priority.check(
                    store.redis,
                    request.identity,
                    seat_priority.Room(resource, request.maximum, len(names)),
                    dry_run=dry_run or not request.remember_wait,
                )
                if not decision.allowed:
                    return max(request.maximum, len(names))
                if dry_run:
                    return len(names)
                receipts = _successor_receipts(pipe, request, now)
                pipe.multi()
                if settled:
                    pipe.hdel(key(request.machine), *settled)
                for budget, expired in budgets:
                    if expired:
                        pipe.hdel(budget.key, *expired)
                for (bucket, name), (_, at) in receipts.items():
                    pipe.hset(bucket, name, at)
                for budget, _ in budgets:
                    pipe.pexpire(budget.key, PENDING_MS)
                pipe.execute()
                request.receipts.update(receipts)
                return len(names)
            except Changed:
                continue


def release_successor(store: RedisStore, request: Successor) -> None:
    from scripts.storage.errors import Changed

    if not request.receipts:
        return
    while True:
        with getattr(store, "redis").pipeline() as pipe:
            try:
                pipe.watch(*(bucket for bucket, _ in request.receipts))
                restore = {
                    (bucket, name): previous
                    for (bucket, name), (previous, at) in request.receipts.items()
                    if pipe.hget(bucket, name) == str(at)
                }
                pipe.multi()
                for (bucket, name), previous in restore.items():
                    if previous is None:
                        pipe.hdel(bucket, name)
                    else:
                        pipe.hset(bucket, name, previous)
                pipe.execute()
                return
            except Changed:
                continue


def release(store: RedisStore, machine: str, slug: str, name: str) -> None:
    store.redis.hdel(key(machine), f"{slug}/{name}")


def _held(
    store: RedisStore, claims: dict, own: str | None, now: int, cache: PassCache | None = None
) -> tuple[list[str], list[str]]:
    records = _records(store, cache)
    agents = _workers(records, own, cache)
    pending = [
        named
        for named, at in claims.items()
        if not any(named.endswith(f"/{agent}") for agent in agents) and _pending(records.get(named), own, now - int(at))
    ]
    return [*agents, *pending], [named for named in claims if named not in pending]


def _records(store: RedisStore, cache: PassCache | None = None) -> Records:
    if cache is not None:
        return cache.once(_scanned, store)
    return _scanned(store)


def _scanned(store: RedisStore) -> Records:
    """Every listed agent by swarm and name. A swarm with no readable list counts by the sessions running here, which
    ``_workers`` adds to the records."""
    listed = agent_lists.everywhere(store.slugs(), store.agents)
    for slug, error in listed.unread.items():
        agent_lists.say(slug, "here", f"the {len(live())} sessions running on this machine", error)
    return {
        f"{slug}/{agent.name}": (f"{slug}/{agent.task}", agent) for slug, rows in listed.rows.items() for agent in rows
    }


def live() -> set[str]:
    from scripts.terminate_agent import sessions

    return {row.name for row in sessions() if row.name and not is_master(row.name)}


def is_master(name: str) -> bool:
    """Whether a session name is a master's or a slave's, by address, plain herdr name or master title; neither holds
    a worker slot."""
    from scripts.swarm_v2.masters import is_title

    return name.startswith(("master@", "master-", "slave@", "slave-")) or is_title(name)


def _workers(records: Records, own: str | None, cache: PassCache | None = None) -> set[str]:
    excluded = {agent.name for task, agent in records.values() if task == own}
    stored = {agent.name for task, agent in records.values() if _local_worker(agent)}
    terminal = {agent.name for _, agent in records.values() if agent.state in ("finished", "ended")}
    return (stored | (live() if cache is None else cache.once(live))) - excluded - terminal


def _pending(record, own: str | None, age: int) -> bool:
    return age < PENDING_MS and (record is None or (record[0] != own and record[1].state == STARTING))


def _local_worker(agent: AgentRecord) -> bool:
    from scripts.hive import scope
    from scripts.swarm.commands import hive_id

    placed = agent.hive or agent.runtime_target.get("host_id")
    return (
        agent.runtime_backend == LOCAL
        and (placed == hive_id() or (not placed and not scope.member()))
        and agent.lane not in (MASTER, SLAVE)
        and agent.state not in ("finished", "ended")
        and (agent.state != STARTING or bool(agent.pane_id))
    )
