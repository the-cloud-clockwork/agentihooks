from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, ParamSpec, cast
from uuid import uuid4

from scripts import seat_priority, session_bands, terminate_agent
from scripts.hive import account_slots, admission, ceiling, headroom, registry
from scripts.hive import scope as hive_scope
from scripts.quick import registry as quick_registry
from scripts.quick.member import DIR_ENV, SEAT_ENV
from scripts.swarm import lease, local_slots
from scripts.swarm import store as swarm_store
from scripts.swarm.store import DEFAULT_LOCAL_MAX_AGENTS, AgentRecord, RedisStore, SwarmConfig
from scripts.terminate_agent import Session, agent_environ

connect: Callable[[Mapping[str, str]], RedisStore] = getattr(swarm_store, "connect")
sessions: Callable[[], list[Session]] = getattr(terminate_agent, "sessions")

SESSION = "AGENTIHOOKS_SUCCESSOR_SESSION"
SWARM = "AGENTIHOOKS_SUCCESSOR_SWARM"
LANE = "AGENTIHOOKS_SUCCESSOR_LANE"
MARK = "AGENTIHOOKS_SUCCESSOR_ADMISSION"
MASTER = "AGENTIHOOKS_SUCCESSOR_MASTER"
EXPORTS = (
    SESSION,
    SWARM,
    LANE,
    MARK,
    MASTER,
    account_slots.HIVE_ENV,
    account_slots.EXECUTION_ENV,
    account_slots.PREVIOUS_ENV,
)


CURRENT: ContextVar[tuple[RedisStore, local_slots.Successor] | None] = ContextVar("successor_admission", default=None)
RESOURCE: ContextVar[tuple[RedisStore, admission.Reservation] | None] = ContextVar("successor_resource", default=None)


@dataclass(frozen=True)
class Limit:
    name: str
    used: int
    maximum: int
    replacement: int = 0
    reservation: str = ""


@dataclass(frozen=True)
class Scope:
    machine: str
    slug: str
    lane: str
    name: str
    predecessor: str = ""
    execution: str = ""


def hive_id() -> str:
    from scripts.swarm.commands import hive_id as current_hive

    return current_hive()


def require_room(limits: Sequence[Limit]) -> None:
    for limit in limits:
        used = limit.used - limit.replacement
        if used >= limit.maximum:
            raise RuntimeError(f"{limit.name} cap: {used} of {limit.maximum} agents")


def predecessor(environ: Mapping[str, str], live: Sequence[Session]) -> Session | None:
    session = environ.get(SESSION) or environ.get("AGENTIHOOKS_PREDECESSOR_SESSION", "")
    return next((row for row in live if session and row.session_id == session), None)


def _records(store: RedisStore, live: Sequence[Session]) -> list[tuple[str, AgentRecord]]:
    records = [
        (slug, record)
        for slug in cast(list[str], store.slugs())
        for record in cast(list[AgentRecord], getattr(store, "agents")(slug))
        if record.state not in ("finished", "ended")
    ]
    known = {record.name for _, record in records}
    for row in live:
        if row.name in known:
            continue
        slug, lane = agent_environ(row.process.pid, (SWARM, LANE))
        if slug and lane in ("eng", "ci", "plan", "review"):
            records.append((slug, AgentRecord(row.name, lane, "", harness=row.target, hive=hive_id())))
            known.add(row.name)
    return records


def _lane_cap(store: RedisStore, scope: Scope, config: SwarmConfig) -> int:
    from scripts.swarm import capacity, plan_cap_floor

    stored = int(getattr(config, f"max_{scope.lane}"))
    if getattr(config, "scaling", "manual") not in swarm_store.AUTOMATIC:
        return stored
    configured = capacity.read(store, scope.slug).get("configured", {})
    effective = {scope.lane: int(configured.get(scope.lane, stored))}
    return plan_cap_floor.held(config, effective, effective)[scope.lane]


def _lane_limits(store: RedisStore, scope: Scope, records: list[tuple[str, AgentRecord]]) -> list[Limit]:
    if not scope.slug or scope.lane in ("master", "slave"):
        return []
    config = store.config(scope.slug)
    agents = [record for slug, record in records if slug == scope.slug and record.lane not in ("master", "slave")]
    lane = [record for record in agents if record.lane == scope.lane]
    result = [
        Limit(
            f"{scope.lane} lane",
            len(lane),
            _lane_cap(store, scope, config),
            int(any(record.name == scope.predecessor for record in lane)),
        )
    ]
    total = int(getattr(config, "max_agents", 0))
    if total:
        result.append(
            Limit("swarm max agents", len(agents), total, int(any(row.name == scope.predecessor for row in agents)))
        )
    return result


def _host_member(row: AgentRecord, machine: str) -> bool:
    placed = row.hive or getattr(row, "runtime_target").get("host_id")
    return placed == machine or (not placed and not hive_scope.member())


def _host_limits(store: RedisStore, scope: Scope, records: list[tuple[str, AgentRecord]]) -> tuple[list[Limit], int]:
    config = store.config(scope.slug) if scope.slug else None
    maximum = config.local_max_agents if config else DEFAULT_LOCAL_MAX_AGENTS
    running, held = local_slots.occupancy(store, scope.machine)
    occupants = local_slots.occupants(store, scope.machine)
    credit = int(scope.predecessor in occupants or scope.name in occupants)
    result = [Limit("local slots", held, maximum, credit)]
    redis: Any = getattr(store, "redis")
    hive = registry.show(redis, scope.machine)
    now = lease.now_ms(store)
    measured = headroom.measure(now, previous=headroom.earlier(redis, scope.machine, now))
    whole = measured and headroom.shared(redis, scope.machine, measured, now)
    top = ceiling.ceiling(hive["max_agents"], whole) if hive else None
    found = admission.room(measured, running, max(0, held - running), top)
    if found.room + credit < 1:
        raise RuntimeError(f"hive room cap: {found.reason}: {found.detail}")
    names = {row.name for _, row in records if _host_member(row, scope.machine)} | local_slots.live()
    if hive is not None:
        cap = hive["max_agents"]
        if cap is not None:
            result.append(Limit("hive max agents", max(held, len(names)), cap, credit))
            maximum = min(maximum, cap)
    previous_name = f"{scope.slug}/{scope.predecessor}"
    exact = f"{previous_name}/{scope.execution}"
    if scope.execution and redis.zscore(admission.key(scope.machine), exact) is not None:
        previous_name = exact
    previous = redis.zscore(admission.key(scope.machine), previous_name) if scope.predecessor else None
    pending = admission.pending(redis, scope.machine) - int(previous is not None and previous > now)
    room = admission.room(measured, running, 0, top).room
    result.append(
        Limit(
            "hive room",
            pending,
            room,
            int(scope.predecessor in names or scope.name in names),
            previous_name if previous is not None else "",
        )
    )
    return result, min(maximum, held + found.room)


def _quick_predecessor(environ: Mapping[str, str], name: str) -> str:
    folder = environ.get(DIR_ENV)
    swarm = quick_registry.load(Path(folder)) if folder else None
    seat = swarm.seat(environ.get(SEAT_ENV, "")) if swarm else None
    if seat and seat.name == name and seat.session_id == environ.get(SESSION):
        return name
    return ""


def _account_identity(environ: dict[str, str], scope: Scope, live: Sequence[Session], store: RedisStore) -> None:
    old = predecessor(environ, live)
    previous_hive, execution = (
        agent_environ(old.process.pid, (account_slots.ADMITTED_HIVE, account_slots.ADMITTED_EXECUTION))
        if old
        else ("", "")
    )
    if previous_hive != scope.machine:
        execution = ""
    environ[account_slots.HIVE_ENV] = scope.machine
    environ[account_slots.PREVIOUS_ENV] = execution or (f"pid:{scope.machine}:{old.process.pid}" if old else "")
    resource = RESOURCE.get()
    token = resource[1].member.rsplit("/", 1)[1] if resource is not None else uuid4().hex
    environ[account_slots.EXECUTION_ENV] = token
    seat_priority.bind(store.redis, token, _priority_identity(store, scope))
    environ[MARK] = "1"
    environ[MASTER] = "1" if scope.lane in ("master", "slave") else "0"


def _scope(environ: Mapping[str, str], name: str, live: Sequence[Session]) -> Scope:
    old = predecessor(environ, live)
    machine = hive_id()
    previous_hive, execution = (
        agent_environ(old.process.pid, (account_slots.ADMITTED_HIVE, account_slots.ADMITTED_EXECUTION))
        if old
        else ("", "")
    )
    return Scope(
        machine,
        environ.get(SWARM) or environ.get("AGENTIHOOKS_SWARM", ""),
        environ.get(LANE) or environ.get("AGENTIHOOKS_SWARM_LANE", "eng"),
        name,
        old.name if old else _quick_predecessor(environ, name),
        execution if previous_hive == machine else "",
    )


def _priority_identity(store: RedisStore, scope: Scope) -> seat_priority.Request:
    previous = seat_priority.recorded(
        store.redis, f"{scope.slug}/{scope.predecessor or scope.name}", scope.machine, scope.lane
    )
    return seat_priority.Request(
        scope.slug,
        scope.name,
        scope.lane,
        previous.profile,
        scope.machine,
        scope.predecessor,
        seat=previous.seat,
    )


def _priority_limits(store: RedisStore, scope: Scope, limits: Sequence[Limit], key: str = "") -> None:
    ordered = _priority_identity(store, scope)
    now = lease.now_ms(store)
    for limit in limits:
        resource = key or f"hive:{scope.machine}"
        reason = f"{limit.name} cap: {limit.used - limit.replacement} of {limit.maximum} agents"
        decision = seat_priority.decide(
            store.redis,
            ordered,
            seat_priority.Resource(resource, limit.used, limit.maximum, limit.replacement, reason),
            now_ms=now,
        )
        if not decision.allowed:
            seat_priority.tell(store.redis, ordered, decision)
            raise RuntimeError(decision.reason)


def _budgets(store: RedisStore, scope: Scope, records: list[tuple[str, AgentRecord]]) -> tuple[local_slots.Budget, ...]:
    if not scope.slug:
        return ()
    config = store.config(scope.slug)
    workers = [row for slug, row in records if slug == scope.slug and row.lane not in ("master", "slave")]
    prefix = store.key(scope.slug, "successor-admission")
    budgets = [
        local_slots.Budget(
            f"{prefix}:{scope.lane}",
            f"{scope.lane} lane",
            _lane_cap(store, scope, config),
            frozenset(row.name for row in workers if row.lane == scope.lane),
        )
    ]
    total = int(getattr(config, "max_agents", 0))
    if total:
        budgets.append(
            local_slots.Budget(f"{prefix}:total", "swarm max agents", total, frozenset(row.name for row in workers))
        )
    return tuple(budgets)


P = ParamSpec("P")


def attempt(run: Callable[P, int]) -> Callable[P, int]:
    @wraps(run)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> int:
        result = 2
        try:
            result = run(*args, **kwargs)
            return result
        finally:
            finish(result == 0)

    return guarded


def finish(success: bool) -> None:
    receipt, resource = CURRENT.get(), RESOURCE.get()
    CURRENT.set(None)
    RESOURCE.set(None)
    if receipt is not None:
        store, request = receipt
        seat_priority.clear(store.redis, seat_priority.Request(request.slug, request.name, request.lane))
    if receipt is not None and not success:
        local_slots.release_successor(*receipt)
    if resource is not None and not success:
        admission.restore(resource[0].redis, resource[1])


def alone(environ: Mapping[str, str]) -> bool:
    """Whether the launch is a quick swarm seat's outside any ledger swarm: one seat replaces one, so no cap applies."""
    return bool(environ.get(DIR_ENV)) and not (environ.get(SWARM) or environ.get("AGENTIHOOKS_SWARM"))


def _store(environ: Mapping[str, str]) -> RedisStore | None:
    """The store that holds the caps; None for a quick seat and, outside a ledger swarm, where no Redis answers."""
    if alone(environ):
        return None
    try:
        return connect(environ)
    except swarm_store.Unreachable:
        if environ.get(SWARM) or environ.get("AGENTIHOOKS_SWARM"):
            raise
        return None


def _claim(store: RedisStore, request: local_slots.Successor, resource: Limit, *, dry_run: bool) -> None:
    held = None
    if not dry_run:
        held = admission.reserve_successor(
            store.redis,
            request.machine,
            f"{request.slug}/{request.name}/{uuid4().hex}",
            resource.maximum + resource.replacement,
            resource.reservation,
            request=seat_priority.Request(
                request.slug,
                request.name,
                request.lane,
                request.profile,
                request.machine,
                request.predecessor,
                request.required_hive,
            ),
        )
        if held is None:
            raise RuntimeError("hive room cap: pending launches filled the resource room")
    try:
        taken = local_slots.claim_successor(store, request, dry_run=dry_run)
        require_room((Limit("local slots", taken, request.maximum),))
    except BaseException:
        if held is not None:
            admission.restore(store.redis, held)
        raise
    if not dry_run:
        CURRENT.set((store, request))
        if held is not None:
            RESOURCE.set((store, held))


def check(environ: dict[str, str], name: str, agent: str, *, dry_run: bool = False) -> bool:
    """Hold the agent caps for a launch; False, with every admission mark dropped, when no store holds any."""
    store = _store(environ)
    if store is None:
        for export in EXPORTS:
            environ.pop(export, None)
        return False
    live = sessions()
    if not environ.get(DIR_ENV) and not (environ.get(SESSION) or environ.get("AGENTIHOOKS_PREDECESSOR_SESSION")):
        from scripts.profiles import binding

        pid, _, _, _ = binding.process()
        old = next((row for row in live if row.process.pid == pid), None)
        if old is not None:
            environ[SESSION] = old.session_id
    scope = _scope(environ, name, live)
    records = _records(store, live)
    try:
        limits, maximum = _host_limits(store, scope, records)
    except RuntimeError as exc:
        ordered = _priority_identity(store, scope)
        decision = seat_priority.decide(
            store.redis,
            ordered,
            seat_priority.Resource(f"hive:{scope.machine}", 1, 0, detail=str(exc)),
            now_ms=lease.now_ms(store),
        )
        seat_priority.tell(store.redis, ordered, decision)
        raise
    lane_limits = _lane_limits(store, scope, records) if scope.lane not in ("master", "slave") else []
    _priority_limits(store, scope, limits)
    _priority_limits(store, scope, lane_limits, f"lane:{scope.slug}:{scope.lane}")
    require_room([*limits, *lane_limits])
    request = local_slots.Successor(
        scope.machine,
        scope.slug,
        name,
        maximum,
        scope.predecessor,
        _budgets(store, scope, records) if scope.lane not in ("master", "slave") else (),
        lane=scope.lane,
    )
    _claim(store, request, next(limit for limit in limits if limit.name == "hive room"), dry_run=dry_run)
    if not dry_run:
        _account_identity(environ, scope, live, store)
    return True


def check_account(harness: str, account: str, environ: Mapping[str, str]) -> None:
    if not environ.get("AGENTIHOOKS_SUCCESSOR_ADMISSION") or environ.get(MASTER) == "1":
        return
    from hooks.context import account_sessions

    live = account_sessions.local_processes().get(harness, {})
    old = predecessor(environ, sessions())
    credit = int(old is not None and old.target == harness and live.get(old.process.pid) == account)
    require_room(
        (
            Limit(
                "session ceiling",
                sum(value == account for value in live.values()),
                session_bands.hive_ceiling(environ),
                credit,
            ),
        )
    )


def quick_environ(base: Mapping[str, str], seat: quick_registry.Seat) -> dict[str, str]:
    return {
        **base,
        SWARM: base.get("AGENTIHOOKS_SWARM", ""),
        LANE: "master" if seat.position == 1 else "eng",
        SESSION: seat.session_id,
        MARK: "1",
    }
