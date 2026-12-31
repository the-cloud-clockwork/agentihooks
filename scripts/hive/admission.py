"""Admit each launch by the measured headroom of the machine it lands on; a pending reservation counts against the room
for fifteen minutes until the controller collects the hive's answer to its launch, live, failed or ambiguous; the CPU
used and pod load readings carry a launched agent's own load from the next heartbeat on, while the five minute load a
hive without a CPU used reading falls back to takes up to five minutes to show it. A pod that publishes its own CPU
reservation keeps the node CPU line, guard included, from giving less room than that reservation still holds."""

import math
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts import seat_priority
from scripts.inbox.record_step import step
from scripts.swarm.keyspace import ROOT

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import Commands
    from scripts.swarm.store import AgentRecord

CPU, RAM, QUOTA, PLACEMENT, NODE_CAP, MISSING = "cpu", "ram", "quota", "placement", "node cap", "missing telemetry"
MAX_AGENTS, DISK = "max agents", "disk"
HELD = "held"
WAIT_MS = "wait_ms"
ADMITTING = "the hive's own admission of the offer is in progress"
HIVE_ADMISSION = "hive admission"
REASONS = (CPU, RAM, DISK, QUOTA, PLACEMENT, NODE_CAP, MAX_AGENTS, MISSING)
HOST_PERCENT = 80
SWARM_PERCENT = 40
AGENT_CENTI = 50
AGENT_CPU_ENV = "AGENTIHOOKS_HIVE_AGENT_CPU"
CPU_STEP = 5
AGENT_MB = 850
PENDING_MS = 900_000
NO_READING = "no fresh headroom reading"
# cpus/load5 shipped with the first headroom reading; a hive daemon still on an older image before total_mb
# joined the schema still publishes them, so a reading missing only the RAM fields is read, not refused.
CORE_FIELDS = ("cpus", "load5")
RAM_FIELDS = frozenset({"available_mb", "total_mb"})
POD_RAM_FIELDS = frozenset({"pod_available_mb", "pod_total_mb"})
POD_CPU_FIELDS = frozenset({"pod_cpus", "pod_load"})
LINE = f"under the {HOST_PERCENT} percent line"
QUOTA_MARKS = ("account has room", "account reservation is full")

_UNBOUNDED = "+inf"


@dataclass(frozen=True)
class Room:
    room: int
    reason: str
    detail: str


@dataclass(frozen=True)
class Reservation:
    machine: str
    member: str
    expires: int
    predecessor: str = ""
    previous: float | None = None
    own_previous: float | None = None


@dataclass(frozen=True)
class AgentCpu:
    centi: int
    source: str


class Held(RuntimeError):
    """The hub kept an offer pending because the asking hive is at its max agents; another hive may take it. With
    ``wait_ms`` the offer is another hive's for that long, and this one need not ask before."""

    def __init__(self, reason: str = "", wait_ms: int = 0) -> None:
        super().__init__(reason)
        self.wait_ms = wait_ms


class Unanswered(TimeoutError):
    """The hub did not answer an admit ask inside the hive's wait, or held its answer while the hive's own admission of
    the offer was still in progress; it may hold an admission the next ask receives."""


def agent_cpu(measured: dict[str, Any]) -> AgentCpu:
    """CPU per agent in hundredths of a CPU and where it comes from: AGENTIHOOKS_HIVE_AGENT_CPU when set, else the
    reading's pod load over the agents it counts, rounded up to the next 0.05 and never below AGENT_CENTI, else
    AGENT_CENTI."""
    setting = _setting()
    if setting:
        return AgentCpu(setting, f"set by {AGENT_CPU_ENV}")
    agents = sum(measured.get("agents", {}).values())
    load = measured.get("pod_load")
    if load is None or not agents:
        return AgentCpu(AGENT_CENTI, "by default")
    centi = CPU_STEP * math.ceil(round(100 * load) / (CPU_STEP * agents))
    return AgentCpu(max(AGENT_CENTI, centi), f"measured from pod load {load:.2f} over {agents} agents")


def _setting() -> int:
    """AGENTIHOOKS_HIVE_AGENT_CPU in hundredths of a CPU, 0 when it is unset, not a number or rounds to no CPU."""
    try:
        return max(0, round(100 * float(os.environ[AGENT_CPU_ENV])))
    except (KeyError, ValueError, OverflowError):
        return 0


def _per_agent(figure: AgentCpu) -> str:
    return f"{figure.centi / 100:g} CPU per agent {figure.source}"


def _host(
    measured: dict[str, Any], pending: int, figure: AgentCpu, front_door: bool = False
) -> list[tuple[int, str, str]]:
    held = _held(pending)
    limits = [_host_cpu(measured, pending, figure, front_door=front_door)]
    if all(field in measured for field in RAM_FIELDS):
        available, total = measured["available_mb"], measured["total_mb"]
        limits.append(
            (
                _ram_room(available, total, pending),
                RAM,
                f"{available} of {total} MB available, {AGENT_MB} MB per agent{held}, fits {{}} more {LINE}",
            )
        )
    return limits


def _host_cpu(
    measured: dict[str, Any], pending: int, figure: AgentCpu, front_door: bool = False
) -> tuple[int, str, str]:
    """The node CPU line: CPU used when the hive reads it, the five minute load only as a fallback and a guard that
    binds while the hive's own CPU is at or above the swarm share. A published CPU reservation the hive's own load
    has not spent floors the room at HOST_PERCENT of what is left of it, ahead of the node-wide reading and the
    guard alike; past that spend the node-wide reading and the guard bind as they do without a reservation."""
    cpus, load5 = measured["cpus"], measured["load5"]
    used, used5, pod_load = (measured.get(field) for field in ("used_cpus", "used_cpus5", "pod_load"))
    reservation = measured.get("pod_cpu_request")
    held = _held(pending)
    loaded = f"five minute load {load5:.2f} on {cpus} CPUs"
    if used is None:
        return (
            _cpu_room(cpus, load5, pending, figure),
            CPU,
            f"{loaded}, {_per_agent(figure)}{held}, fits {{}} more {LINE}",
        )
    shown = f"{used:.2f} of {cpus} CPUs used, {loaded}"
    own, measure = _own(used, used5, pod_load)
    reserved = reserved_room(measured, pending)
    kept = f", kept to its {reservation:g} CPU reservation" if reserved is not None else ""
    if not front_door and 100 * load5 > HOST_PERCENT * cpus and 100 * own >= SWARM_PERCENT * cpus:
        if reserved is None:
            return 0, CPU, f"{shown} with {measure} at or above the {SWARM_PERCENT} percent swarm share, fits {{}} more"
        return (
            reserved,
            CPU,
            f"{shown} with {measure} at or above the {SWARM_PERCENT} percent swarm share{kept}, fits {{}} more",
        )
    room = _cpu_room(cpus, used, pending, figure)
    if reserved is not None and reserved > room:
        return reserved, CPU, f"{shown}{kept}, {_per_agent(figure)}{held}, fits {{}} more {LINE}"
    return (
        room,
        CPU,
        f"{shown}, {_per_agent(figure)}{held}, fits {{}} more {LINE}",
    )


def _own(used: float, used5: float | None, pod_load: float | None) -> tuple[float, str]:
    """The hive's own CPU the load guard judges: its pod load when it runs in a pod, else the node's CPU used or its
    five minute average when that is higher, so one quiet reading does not release the guard."""
    if pod_load is not None:
        return pod_load, f"pod load {pod_load:.2f}"
    if used5 is not None and used5 > used:
        return used5, f"five minute CPU used {used5:.2f}"
    return used, "CPU used"


def _held(pending: int) -> str:
    return f" with {pending} pending launches" if pending else ""


def _cpu_room(cpus: float, load: float, pending: int, figure: AgentCpu) -> int:
    return int((HOST_PERCENT * cpus - 100 * load) // figure.centi) - pending


def reserved_room(measured: dict[str, Any], pending: int = 0) -> int | None:
    """Room from a published CPU reservation while the hive's own load has not spent it: HOST_PERCENT of what is
    left of it divided by the CPU per agent, less pending launches; None with no CPU used reading, no reservation or
    once the hive's own load reaches it, where the guarantee gives no more."""
    used, reservation = measured.get("used_cpus"), measured.get("pod_cpu_request")
    if used is None or reservation is None:
        return None
    own, _ = _own(used, measured.get("used_cpus5"), measured.get("pod_load"))
    if own >= reservation:
        return None
    return max(0, _cpu_room(reservation, own, pending, agent_cpu(measured)))


def _ram_room(available: int, total: int, pending: int) -> int:
    return (available * 100 - (100 - HOST_PERCENT) * total) // (100 * AGENT_MB) - pending


def memory_room(measured: dict[str, Any] | None, pending: int) -> int | None:
    """How many more agents fit under the memory line of a hive and of its pod, None with no memory reading."""
    pairs = (("available_mb", "total_mb"), ("pod_available_mb", "pod_total_mb"))
    found = measured or {}
    rooms = [_ram_room(found[free], found[total], pending) for free, total in pairs if free in found and total in found]
    return min(rooms, default=None)


def _pod(measured: dict[str, Any], pending: int, figure: AgentCpu) -> list[tuple[int, str, str]]:
    held = _held(pending)
    limits = []
    if all(field in measured for field in POD_CPU_FIELDS):
        cpus, load = measured["pod_cpus"], measured["pod_load"]
        limits.append(
            (
                _cpu_room(cpus, load, pending, figure),
                CPU,
                f"pod load {load:.2f} on a {cpus:g} CPU limit, {_per_agent(figure)}{held}, fits {{}} more {LINE}",
            )
        )
    if all(field in measured for field in POD_RAM_FIELDS):
        available, total = measured["pod_available_mb"], measured["pod_total_mb"]
        limits.append(
            (
                _ram_room(available, total, pending),
                RAM,
                f"pod {available} of {total} MB available, {AGENT_MB} MB per agent{held}, fits {{}} more {LINE}",
            )
        )
    return limits


def _first(measured: dict, pending: int) -> list[tuple[int, str, str]]:
    held = _held(pending)
    limits = []
    for free, size, prefix in (("available_mb", "total_mb", ""), ("pod_available_mb", "pod_total_mb", "pod ")):
        if all(name in measured for name in (free, size)):
            available, total = measured[free], measured[size]
            used = 100 - available * 100 // total
            shown = f"{prefix}{available} of {total} MB available, {used} percent used"
            if available * 100 <= (100 - HOST_PERCENT) * total:
                limits.append((0, RAM, f"{shown}, at or above the {HOST_PERCENT} percent line"))
            else:
                fits = max(1, _ram_room(available, total, 0)) - pending
                limits.append((fits, RAM, f"{shown}, {AGENT_MB} MB per agent{held}, fits {{}} more {LINE}"))
    return limits or [(0, MISSING, "no memory reading")]


def _swarm(
    measured: dict[str, Any], agents: int, max_agents: int | None, figure: AgentCpu
) -> list[tuple[int, str, str]]:
    cpus, total = measured["cpus"], measured["total_mb"]
    cpu = int(SWARM_PERCENT * cpus / figure.centi) - agents
    ram = SWARM_PERCENT * total // (100 * AGENT_MB) - agents
    share = f"under the {SWARM_PERCENT} percent swarm share"
    each = f"{figure.centi / 100:g} CPU each {figure.source}"
    limits = [
        (cpu, CPU, f"{agents} swarm agents at {each} on {cpus} CPUs, fits {{}} more {share}"),
        (ram, RAM, f"{agents} swarm agents at {AGENT_MB} MB each in {total} MB, fits {{}} more {share}"),
    ]
    if max_agents is None:
        return limits
    return [limit for limit in limits if limit[0] >= max_agents - agents]


def room(
    measured: dict[str, Any] | None,
    swarm_agents: int | None = None,
    pending: int = 0,
    max_agents: int | None = None,
    first: bool = False,
    swarm_running: int = 0,
    swarm_max_agents: int = 0,
) -> Room:
    if swarm_max_agents and swarm_running >= swarm_max_agents:
        return Room(0, MAX_AGENTS, f"{swarm_running} of {swarm_max_agents} agents in the swarm")
    return _room(measured, pending, first, False, swarm_agents, max_agents)


def front_door_room(measured: dict[str, Any] | None, pending: int = 0, first: bool = False) -> Room:
    return _room(measured, pending, first, True)


def _room(
    measured: dict[str, Any] | None,
    pending: int,
    first: bool,
    front_door: bool,
    swarm_agents: int | None = None,
    max_agents: int | None = None,
) -> Room:
    if measured is None or any(field not in measured for field in CORE_FIELDS):
        return Room(0, MISSING, NO_READING)
    free, floor = measured.get("disk_free_gb"), measured.get("disk_floor_gb")
    if free is not None and floor is not None and free < floor:
        return Room(0, DISK, f"{free} GB free on the agent home, below the {floor} GB worktree floor")
    figure = agent_cpu(measured)
    limits = _host(measured, pending, figure, front_door=front_door) + _pod(measured, pending, figure)
    if first:
        limits = _first(measured, pending) + [limit for limit in limits if limit[1] == CPU]
    if swarm_agents is not None and all(field in measured for field in RAM_FIELDS):
        limits += _swarm(measured, swarm_agents, max_agents, figure)
    count, reason, detail = min(limits, key=lambda limit: limit[0])
    count = max(0, count)
    return Room(count, reason, detail.format(count))


def capped(found: Room, agents: int, max_agents: int) -> Room:
    left = max(0, max_agents - agents)
    if left >= found.room:
        return found
    return Room(left, MAX_AGENTS, f"{agents} of {max_agents} agents on the hive, fits {left} more")


def refusal(found: Room) -> str:
    return "" if found.room else f"{found.reason}: {found.detail}"


def key(machine: str) -> str:
    return f"{ROOT}:admission:{machine}"


def reserve(
    redis: "StoreClient",
    machine: str,
    member: str | seat_priority.Request,
    limit: int,
    ttl_ms: int = PENDING_MS,
    waits: tuple[seat_priority.Wait, ...] = (),
) -> tuple[bool, int]:
    name = key(machine)
    request = member if isinstance(member, seat_priority.Request) else seat_priority.Request(member)
    resource = f"hive:{machine}"

    def body(commands: "Commands") -> list[int]:
        now = commands.now_ms()
        commands.zremrangebyscore(name, "-inf", now)
        held = commands.zcard(name)
        own = int(commands.zscore(name, request.member) is not None)
        if not seat_priority.judge(commands, request, seat_priority.Room(resource, limit, held, own, waits)).allowed:
            return [0, held]
        if own:
            return [1, held]
        commands.zadd(name, {request.member: now + ttl_ms})
        commands.pexpire(name, ttl_ms)
        return [1, held]

    admitted, held = step(redis, body, (name, *seat_priority.wait_keys(request, resource)))
    return bool(admitted), int(held)


def reserve_successor(
    redis: "StoreClient",
    machine: str,
    member: str | seat_priority.Request,
    limit: int,
    predecessor: str = "",
    *,
    remember_wait: bool = True,
) -> Reservation | None:
    name = key(machine)
    request = member if isinstance(member, seat_priority.Request) else seat_priority.Request(member)
    resource = f"hive:{machine}"

    def body(commands: "Commands") -> tuple[int, float | None, float | None] | None:
        now = commands.now_ms()
        commands.zremrangebyscore(name, "-inf", now)
        previous = commands.zscore(name, predecessor) if predecessor else None
        own = commands.zscore(name, request.member)
        credit = int(own is not None) + int(previous is not None and predecessor != request.member)
        room = seat_priority.Room(resource, limit, commands.zcard(name), credit)
        if not seat_priority.judge(commands, request, room, remember_wait=remember_wait).allowed:
            return None
        if previous is not None:
            commands.zrem(name, predecessor)
        expires = max(now + PENDING_MS, int(own or 0) + 1)
        commands.zadd(name, {request.member: expires})
        commands.pexpire(name, PENDING_MS)
        return expires, previous, own

    taken = step(redis, body, (name, *seat_priority.wait_keys(request, resource)))
    return (
        Reservation(machine, request.member, taken[0], predecessor, taken[1], taken[2]) if taken is not None else None
    )


def restore(redis: "StoreClient", reservation: Reservation) -> None:
    name = key(reservation.machine)

    def body(commands: "Commands") -> None:
        if commands.zscore(name, reservation.member) != reservation.expires:
            return
        commands.zrem(name, reservation.member)
        if reservation.own_previous is not None and reservation.own_previous > commands.now_ms():
            commands.zadd(name, {reservation.member: reservation.own_previous})
            commands.pexpire(name, PENDING_MS)
        if (
            reservation.previous is not None
            and reservation.previous > commands.now_ms()
            and commands.zscore(name, reservation.predecessor) is None
        ):
            commands.zadd(name, {reservation.predecessor: reservation.previous})
            commands.pexpire(name, PENDING_MS)

    step(redis, body, (name,))


def record(redis: "StoreClient", machine: str, member: str, totals: str = "") -> None:
    """Hold a pending workstation launch; with a totals hash, count it admitted in the same call."""
    name = key(machine)

    def body(commands: "Commands") -> None:
        commands.zadd(name, {member: commands.now_ms() + PENDING_MS})
        commands.pexpire(name, PENDING_MS)
        if totals:
            commands.hincrby(totals, "admitted", 1)

    step(redis, body, (name, totals) if totals else (name,))


def pending(redis: "StoreClient", machine: str) -> int:
    """Count the unexpired launch reservations on ``machine`` by the Redis server clock with read commands only. A
    hive member may only read other hives' admission keys, and Redis declares every key an EVAL names written."""
    seconds, micros = redis.time()  # pyright: ignore[reportUnknownMemberType]
    return int(redis.zcount(key(machine), f"({seconds * 1000 + micros // 1000}", _UNBOUNDED))


def physical_room(
    redis: "StoreClient",
    machine: str,
    rows: dict[str, list["AgentRecord"]],
    reading: dict[str, Any] | None,
    own: tuple[str, ...] = (),
) -> int | None:
    from scripts.hive import registry, reports
    from scripts.swarm.execution import TERMINAL_STATES

    cap = (registry.show(redis, machine) or {}).get("max_agents")
    if cap is None:
        return None
    agents = [agent for group in rows.values() for agent in group]
    taken = reports.sessions_among(agents, machine, reading)
    seconds, micros = redis.time()
    now = seconds * 1000 + micros // 1000
    pending = {"/".join(member.split("/")[:2]) for member in redis.zrangebyscore(key(machine), f"({now}", _UNBOUNDED)}
    live = {
        f"{slug}/{agent.name}"
        for slug, group in rows.items()
        for agent in group
        if (agent.hive or reports.host(agent) or machine) == machine and agent.state not in TERMINAL_STATES
    }
    reported = {name for names in (reading or {}).get("sessions", {}).values() for name in names}
    represented = {member for member in pending if member in live or member.split("/", 1)[-1] in reported}
    credit = any(
        member not in represented and (member in live or member.split("/", 1)[-1] in reported)
        for member in own
        if member
    )
    return max(0, cap - taken + len(represented) + int(credit))


def release(redis: "StoreClient", machine: str, member: str) -> None:
    redis.zrem(key(machine), member)
    seat_priority.forget(redis, f"hive:{machine}", member)


def category(reason: str) -> str:
    for found in (CPU, RAM, DISK, MAX_AGENTS, MISSING):
        if f"{found}: " in reason:
            return found
    if NODE_CAP in reason:
        return NODE_CAP
    if any(mark in reason for mark in QUOTA_MARKS) or QUOTA in reason.replace(":", " ").split():
        return QUOTA
    return PLACEMENT


def counts(waits: dict) -> dict:
    found = dict.fromkeys(REASONS, 0)
    for row in waits.values():
        found[category(row["reason"])] += 1
    return {reason: count for reason, count in found.items() if count}


def status_lines(waits: dict) -> list[str]:
    shown = "  ".join(f"{reason} {count}" for reason, count in counts(waits).items())
    return [f"admission refusals  {shown}"] if shown else []


def hive_lines(hives: list[dict[str, Any]]) -> list[str]:
    """One line per hive naming its admission room and the limit that binds it."""
    return [f"hive {hive['id']}  admission room {hive['room']}  {hive['limit']}" for hive in hives]


def binding(hives: list[dict[str, Any]], others: dict[str, int | None]) -> str:
    """The limit that binds spawning: the smallest of the summed hive admission room and the other known rooms, hive
    admission first on a tie; at zero hive room it names each hive's refusing limit."""
    room = sum(hive["room"] for hive in hives)
    limits = {HIVE_ADMISSION: room, **{name: count for name, count in others.items() if count is not None}}
    name = min(limits, key=limits.__getitem__)
    line = f"binding limit {name}, room {limits[name]}"
    if name != HIVE_ADMISSION or room:
        return line
    return line + ": " + "; ".join(f"hive {hive['id']} {hive['refusal']}" for hive in hives)


def view_lines(
    hives: list[dict[str, Any]], others: dict[str, int | None], refused: dict[str, str] | None = None
) -> list[str]:
    """The hive admission lines, a line naming each live hive whose pending admission count the Redis role refused,
    and the binding limit line over the hives read; none when no hive is live."""
    named = [f"hive {hive}  admission count unreadable: {reason}" for hive, reason in (refused or {}).items()]
    return [*hive_lines(hives), *named, binding(hives, others)] if hives else named
