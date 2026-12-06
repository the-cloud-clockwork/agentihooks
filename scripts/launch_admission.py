from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from scripts import session_bands
from scripts.hive import account_slots, admission, ceiling, headroom, registry
from scripts.quick import registry as quick_registry
from scripts.quick.member import DIR_ENV, SEAT_ENV
from scripts.swarm import lease, local_slots
from scripts.swarm.commands import hive_id
from scripts.swarm.store import DEFAULT_LOCAL_MAX_AGENTS, AgentRecord, RedisStore, connect
from scripts.terminate_agent import Session, agent_environ, sessions

SESSION = "AGENTIHOOKS_SUCCESSOR_SESSION"
SWARM = "AGENTIHOOKS_SUCCESSOR_SWARM"
LANE = "AGENTIHOOKS_SUCCESSOR_LANE"
MARK = "AGENTIHOOKS_SUCCESSOR_ADMISSION"
MASTER = "AGENTIHOOKS_SUCCESSOR_MASTER"
EXPORTS = (SESSION, SWARM, LANE, MARK, MASTER, account_slots.HIVE_ENV, account_slots.EXECUTION_ENV)


@dataclass(frozen=True)
class Limit:
    name: str
    used: int
    maximum: int
    replacement: int = 0


@dataclass(frozen=True)
class Scope:
    machine: str
    slug: str
    lane: str
    name: str
    predecessor: str = ""


def require_room(limits: Sequence[Limit]) -> None:
    for limit in limits:
        used = limit.used - limit.replacement
        if used >= limit.maximum:
            raise RuntimeError(f"{limit.name} cap: {used} of {limit.maximum} agents")


def predecessor(environ: Mapping[str, str], live: Sequence[Session]) -> Session | None:
    session = environ.get(SESSION) or environ.get("AGENTIHOOKS_PREDECESSOR_SESSION", "")
    return next((row for row in live if session and row.session_id == session), None)


def _records(store: RedisStore) -> list[tuple[str, AgentRecord]]:
    return [
        (slug, record)
        for slug in store.slugs()
        for record in store.agents(slug)
        if record.state not in ("finished", "ended")
    ]


def _lane_limits(store: RedisStore, scope: Scope, records: list[tuple[str, AgentRecord]]) -> list[Limit]:
    if not scope.slug or scope.lane == "master":
        return []
    config = store.config(scope.slug)
    agents = [record for slug, record in records if slug == scope.slug and record.lane != "master"]
    lane = [record for record in agents if record.lane == scope.lane]
    result = [
        Limit(
            f"{scope.lane} lane",
            len(lane),
            getattr(config, f"max_{scope.lane}"),
            int(any(record.name == scope.predecessor for record in lane)),
        )
    ]
    total = int(getattr(config, "max_agents", 0))
    if total:
        result.append(
            Limit("swarm max agents", len(agents), total, int(any(row.name == scope.predecessor for row in agents)))
        )
    return result


def _host_limits(store: RedisStore, scope: Scope, records: list[tuple[str, AgentRecord]]) -> tuple[list[Limit], int]:
    config = store.config(scope.slug) if scope.slug else None
    maximum = config.local_max_agents if config else DEFAULT_LOCAL_MAX_AGENTS
    running, held = local_slots.occupancy(store, scope.machine)
    credit = int(scope.predecessor in local_slots.occupants(store, scope.machine))
    result = [Limit("local slots", held, maximum, credit)]
    hive = registry.show(store.redis, scope.machine)
    now = lease.now_ms(store)
    measured = headroom.measure(0, now, previous=headroom.read(store.redis, scope.machine, now))
    top = ceiling.ceiling(hive["max_agents"], measured) if hive else None
    found = admission.room(measured, running, max(0, held - running), top)
    if found.room + credit < 1:
        raise RuntimeError(f"hive room cap: {found.reason}: {found.detail}")
    if hive is not None:
        names = {
            row.name for _, row in records if row.lane != "master" and (row.hive or scope.machine) == scope.machine
        } | local_slots.live()
        cap = hive["max_agents"]
        if cap is not None:
            result.append(Limit("hive max agents", max(held, len(names)), cap, credit))
            maximum = min(maximum, cap)
    return result, min(maximum, held + found.room)


def _quick_predecessor(environ: Mapping[str, str], name: str) -> str:
    folder = environ.get(DIR_ENV)
    swarm = quick_registry.load(Path(folder)) if folder else None
    seat = swarm.seat(environ.get(SEAT_ENV, "")) if swarm else None
    if seat and seat.name == name and seat.session_id == environ.get(SESSION):
        return name
    return ""


def _account_identity(environ: dict[str, str], scope: Scope, live: Sequence[Session]) -> None:
    old = predecessor(environ, live)
    previous_hive, execution = (
        agent_environ(old.process.pid, (account_slots.ADMITTED_HIVE, account_slots.ADMITTED_EXECUTION))
        if old
        else ("", "")
    )
    if previous_hive != scope.machine:
        execution = ""
    environ[account_slots.HIVE_ENV] = scope.machine
    environ[account_slots.EXECUTION_ENV] = execution or uuid4().hex
    environ[MARK] = "1"
    environ[MASTER] = "1" if scope.lane == "master" else "0"


def _scope(environ: Mapping[str, str], name: str, live: Sequence[Session]) -> Scope:
    old = predecessor(environ, live)
    return Scope(
        hive_id(),
        environ.get(SWARM) or environ.get("AGENTIHOOKS_SWARM", ""),
        environ.get(LANE) or environ.get("AGENTIHOOKS_SWARM_LANE", "eng"),
        name,
        old.name if old else _quick_predecessor(environ, name),
    )


def check(environ: dict[str, str], name: str, agent: str, *, dry_run: bool = False) -> None:
    store = connect(environ)
    live = sessions()
    if not environ.get(DIR_ENV) and not (environ.get(SESSION) or environ.get("AGENTIHOOKS_PREDECESSOR_SESSION")):
        from scripts.profiles import binding

        pid, _, _, _ = binding.process()
        old = next((row for row in live if row.process.pid == pid), None)
        if old is not None:
            environ[SESSION] = old.session_id
    scope = _scope(environ, name, live)
    if scope.lane != "master":
        records = _records(store)
        limits, maximum = _host_limits(store, scope, records)
        require_room([*limits, *_lane_limits(store, scope, records)])
        if not dry_run:
            request = local_slots.Successor(scope.machine, scope.slug, name, maximum, scope.predecessor)
            taken = local_slots.claim_successor(store, request)
            require_room((Limit("local slots", taken, maximum),))
    if not dry_run:
        _account_identity(environ, scope, live)


def check_account(harness: str, account: str, environ: Mapping[str, str]) -> None:
    if not environ.get("AGENTIHOOKS_SUCCESSOR_ADMISSION"):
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
