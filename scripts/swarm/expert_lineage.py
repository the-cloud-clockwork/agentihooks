"""The record of an expert lineage: one saved mission, one seat, and the state only code moves.

The master or the operator starts a lineage from a mission document. The mission text is saved once under its
digest, so every expert that ever occupies the lineage's seat reads the same words. A lineage is running until it
ends; this module is the only writer of the lineage records and of the saved missions.
"""

import json
from collections.abc import Callable, Iterable
from dataclasses import MISSING, dataclass, fields, replace
from typing import Any, cast

from scripts.inbox.seats import seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm import expert_launch, expert_mission, naming
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import SwarmError

LINEAGES = "expert-lineages"
MISSIONS = "expert-missions"
SEQUENCE = "expert-seq"
ACTIVE = "expert-running"
PROOFS = "expert-proofs"
LAUNCHES = "expert-launches"
FAILURES = "expert-launch-failures"
WAITS = "expert-launch-waits"
ROOM_HOLDS = "expert-room-holds"
HOLD_MS = OPEN_MS = 15 * 60_000
CLOSING = "expert-closing"
RUNNING = "running"
STOPPED = "stopped"
COMPLETE = "complete"
PROVEN = "mission proof accepted"
NO_RUNNING = "no running expert lineage"
UNFINISHED = (
    "Lineage {lineage} ended on its mission proof, but its completion did not finish. Run "
    "`agentihooks swarm {slug} expert complete <proof>` again with the same proof: it tells the master, keeps the "
    "recap and ends your seat."
)


@dataclass(frozen=True)
class Affinity:
    workstation: bool = False
    hive: str = ""


@dataclass(frozen=True)
class Lineage:
    """One lineage: its id is its seat label, its mission is the address of the saved text."""

    id: str
    seat: str
    mission: str
    title: str
    source: str
    effort: str
    state: str
    started_by: str
    started_at: int
    ended_by: str = ""
    ended_at: int = 0
    note: str = ""
    workstation: bool = False
    hive: str = ""


def _read(raw: str) -> Lineage:
    row = json.loads(raw)
    lineage = Lineage(**{field.name: row[field.name] for field in fields(Lineage) if field.name in row})
    return replace(lineage, effort=expert_launch.held(lineage.effort))


def _dump(lineage: Lineage, previous: str | None = None) -> str:
    row: dict[str, Any] = json.loads(previous) if previous is not None else {}
    for field in fields(lineage):
        value = getattr(lineage, field.name)
        if previous is not None or field.default is MISSING or value != field.default:
            row[field.name] = value
    return json.dumps(row)


def _start(
    store: Any,
    slug: str,
    text: str,
    source: str,
    effort: str,
    starter: tuple[str, int],
    affinity: Affinity,
) -> Lineage:
    found = expert_mission.problems(text)
    if found:
        raise SwarmError("mission refused; fix the document and start again:\n" + "\n".join(f"- {p}" for p in found))
    if effort not in expert_launch.EFFORTS:
        raise SwarmError(f"an expert runs at effort {' or '.join(expert_launch.EFFORTS)}, not {effort}")
    policy = expert_launch.policy()
    key, active, sequence = (store.key(slug, part) for part in (LINEAGES, ACTIVE, SEQUENCE))
    by, at = starter

    def write(pipe: Any) -> Lineage:
        names = sorted(pipe.smembers(active))
        raws = pipe.hmget(key, names) if names else []
        places = [row.id for raw in raws if raw and (row := _read(raw)).state == RUNNING]
        if len(places) >= policy.cap:
            raise SwarmError(
                f"expert cap {policy.cap} reached for swarm {slug}; places held by: {', '.join(places) or 'none'}"
            )
        number = int(pipe.get(sequence) or 0) + 1
        name = naming.seat_label(expert_launch.LANE, number)
        lineage = Lineage(
            id=name,
            seat=seat_address(slug, name),
            mission=expert_mission.address(slug, text),
            title=expert_mission.title(text),
            source=source,
            effort=expert_launch.held(effort),
            state=RUNNING,
            started_by=by,
            started_at=at,
            workstation=affinity.workstation,
            hive=affinity.hive,
        )
        pipe.multi()
        pipe.set(sequence, number)
        pipe.hset(store.key(slug, MISSIONS), expert_mission.digest(text), text)
        pipe.hset(key, name, _dump(lineage))
        pipe.sadd(active, name)
        return lineage

    return store.redis.transaction(write, key, active, sequence, value_from_callable=True)


def start(store: Any, slug: str, text: str, source: str, effort: str, by: str, at: int) -> Lineage:
    return _start(store, slug, text, source, effort, (by, at), Affinity())


def start_workstation(store: Any, slug: str, text: str, source: str, effort: str, by: str, at: int) -> Lineage:
    return _start(store, slug, text, source, effort, (by, at), Affinity(workstation=True))


def start_hive(
    store: Any, slug: str, text: str, source: str, effort: str, starter: tuple[str, int], hive: str
) -> Lineage:
    if not hive:
        raise SwarmError("an expert lineage hive must be named")
    return _start(store, slug, text, source, effort, starter, Affinity(hive=hive))


def get(store: Any, slug: str, name: str) -> Lineage:
    """The lineage of that id; an unknown id is refused."""
    raw = store.redis.hget(store.key(slug, LINEAGES), name)
    if not raw:
        raise SwarmError(f"swarm {slug} has no expert lineage {name}")
    return _read(raw)


def _mark_placement(store: Any, slug: str, name: str, workstation: bool, hive: str) -> Lineage:
    key = store.key(slug, LINEAGES)

    def write(pipe: Any) -> Lineage:
        raw = pipe.hget(key, name)
        if not raw:
            raise SwarmError(f"swarm {slug} has no expert lineage {name}")
        found = _read(raw)
        if found.state != RUNNING:
            raise SwarmError(f"expert lineage {name} is {found.state}, not {RUNNING}")
        changed = replace(found, workstation=workstation, hive=hive)
        pipe.multi()
        pipe.hset(key, name, _dump(changed, raw))
        return changed

    return store.redis.transaction(write, key, value_from_callable=True)


def mark_workstation(store: Any, slug: str, name: str) -> Lineage:
    return _mark_placement(store, slug, name, True, "")


def mark_hive(store: Any, slug: str, name: str, hive: str) -> Lineage:
    if not hive:
        raise SwarmError("an expert lineage hive must be named")
    return _mark_placement(store, slug, name, False, hive)


def placement_task(lineage: Lineage) -> dict[str, Any]:
    return {
        "id": lineage.id,
        **({"workstation": True} if getattr(lineage, "workstation", False) else {}),
        **({"hive": lineage.hive} if getattr(lineage, "hive", "") else {}),
    }


def on_hive(store: Any, lineages: list[Lineage], hive: str) -> list[Lineage]:
    matching = [lineage for lineage in lineages if not getattr(lineage, "hive", "") or lineage.hive == hive]
    if not any(getattr(lineage, "workstation", False) for lineage in matching):
        return matching
    from scripts.hive import placement, registry
    from scripts.swarm.commands import hive_id

    workstations = {each["id"] for each in placement.workstation_hives(registry.hives(store.redis), hive_id())}
    return [lineage for lineage in matching if not getattr(lineage, "workstation", False) or hive in workstations]


def runs(store: Any, slug: str, name: str) -> bool:
    """Whether a lineage of that id is among the running ones. An id the swarm does not hold is not running, so the
    reap asks this of any expert record without raising."""
    return any(lineage.id == name for lineage in running(store, slug))


def goes_on(store: Any, slug: str, agent: Any) -> bool:
    """Whether the agent is an expert whose lineage still runs: its seat is kept for it or gets a successor."""
    return agent.lane == expert_launch.LANE and runs(store, slug, agent.task)


def experts(store: Any, slug: str, name: str) -> tuple[str, ...]:
    """Every expert that held the seat of the lineage, first to last, read from the seat's history."""
    held: list[dict[str, Any]] = store.seats.history(get(store, slug, name).seat)
    return tuple(dict.fromkeys(row["occupant"] for row in held))


def resumed(store: Any, slug: str, agent: Any) -> Any:
    """The record an agent resumes from: an expert's at the effort of its lineage, whatever its session last reported,
    and another lane's as it is."""
    if agent.lane != expert_launch.LANE:
        return agent
    return replace(agent, effort=get(store, slug, agent.task).effort)


def running_keys(store: Any, slug: str) -> list[str]:
    """The keys running reads."""
    return [store.key(slug, part) for part in (ACTIVE, LINEAGES)]


def running(store: Any, slug: str) -> list[Lineage]:
    """The lineages of the swarm that have not ended, in the order started. The set of their ids bounds the read, so
    code that runs every pass never reads the lineages that ended."""
    return sorted(_indexed(store, slug, ACTIVE), key=lambda row: (row.started_at, len(row.id), row.id))


def waiting(store: Any, slug: str, agents: Iterable[Any]) -> list[Lineage]:
    """The running lineages of the swarm that have no live expert among the agents: none of the expert lane holds the
    lineage in a state that has not ended. A lineage never seated, or whose expert finished on a handoff or ended and
    waits on the reap, waits for the successor the expert seats step places."""
    live = {agent.task for agent in agents if agent.lane == expert_launch.LANE and agent.state not in TERMINAL_STATES}
    return [lineage for lineage in running(store, slug) if lineage.id not in live]


def room_held(store: Any, slug: str, name: str, hive: str, now: int) -> bool:
    """Whether the hive still keeps room for the next expert of the lineage. The first call starts the hold, which
    ends after HOLD_MS; OPEN_MS later the hive may hold again. Each expert of the lineage has its own hold."""
    key = _hold_key(store, slug, name, hive)
    store.redis.set(key, now, nx=True, px=HOLD_MS + OPEN_MS)
    return now - int(store.redis.get(key) or now) < HOLD_MS


def hold_runs(store: Any, slug: str, name: str, hive: str, now: int) -> bool:
    """Whether a hold ``room_held`` started on the hive for the next expert of the lineage still runs; starts none."""
    started = store.redis.get(_hold_key(store, slug, name, hive))
    return started is not None and now - int(started) < HOLD_MS


def _hold_key(store: Any, slug: str, name: str, hive: str) -> str:
    return store.key(slug, ROOM_HOLDS, name, str(launches(store, slug, name)), hive)


def _indexed(store: Any, slug: str, index: str) -> list[Lineage]:
    """The lineages an index set names, read by its ids; an id whose record is gone is left out."""
    names: list[str] = list(store.redis.smembers(store.key(slug, index)))
    raws: list[str | None] = store.redis.hmget(store.key(slug, LINEAGES), names) if names else []
    return [_read(raw) for raw in raws if raw]


def mission(store: Any, slug: str, lineage: Lineage) -> str:
    """The saved mission text of the lineage; a mission that is gone or no longer matches its address is refused."""
    text = store.redis.hget(store.key(slug, MISSIONS), lineage.mission.rpartition("/")[2]) or ""
    if expert_mission.address(slug, text) != lineage.mission:
        raise SwarmError(f"the saved mission of lineage {lineage.id} is missing or does not match {lineage.mission}")
    return text


def saved(store: Any, slug: str, digest: str) -> bool:
    """Whether the swarm holds a saved mission under that digest."""
    return bool(store.redis.hexists(store.key(slug, MISSIONS), digest))


def stop(store: Any, slug: str, name: str, by: str, note: str, at: int) -> Lineage:
    """End a running lineage by its starter's order; a note says why, and a lineage that already ended is refused."""
    if not note.strip():
        raise SwarmError("stopping a lineage needs a note that says why")
    return _end(store, slug, name, lambda found: replace(found, state=STOPPED, ended_by=by, ended_at=at, note=note), "")


def cannot(store: Any, slug: str, name: str, by: str, note: str, at: int) -> Lineage:
    if not note.strip():
        raise SwarmError("an expert that cannot go on reports why")
    found = get(store, slug, name)
    if found.state == STOPPED and found.ended_by == by and found.note == note:
        return found
    return _end(
        store,
        slug,
        name,
        lambda row: replace(row, state=STOPPED, ended_by=by, ended_at=at, note=note),
        "",
        report=True,
    )


def complete(store: Any, slug: str, name: str, by: str, proof: str, at: int) -> Lineage:
    """End a running lineage on the mission proof its expert handed in, keep that proof and owe the lineage its
    closing steps; a lineage that already ended is refused. The caller has checked the proof."""

    def proven(found: Lineage) -> Lineage:
        return replace(found, state=COMPLETE, ended_by=by, ended_at=at, note=PROVEN)

    return _end(store, slug, name, proven, proof)


def proof(store: Any, slug: str, name: str) -> str:
    """The mission proof the lineage ended on, empty when it holds none."""
    return store.redis.hget(store.key(slug, PROOFS), name) or ""


def launches(store: Any, slug: str, name: str) -> int:
    """How many experts of the lineage launched so far."""
    return int(store.redis.hget(store.key(slug, LAUNCHES), name) or 0)


def launched(store: Any, slug: str, name: str) -> int:
    """Count one more launched expert of the lineage and return its number in the lineage."""
    return int(store.redis.hincrby(store.key(slug, LAUNCHES), name, 1))


def unlaunched(store: Any, slug: str, name: str) -> int:
    """Take back the count of an expert whose spawn failed after it was counted, and return the count left."""
    return int(store.redis.hincrby(store.key(slug, LAUNCHES), name, -1))


def launch_failed(store: Any, slug: str, name: str, agent: str, reason: str, at: int) -> None:
    """Keep the last failed launch of a running lineage beside its record: why it failed, the expert that did not
    start and when, in place of the reason it waited. The record itself keeps its shape, so a member on an older
    release still reads it. A lineage that ended, or that the swarm does not hold, gets none."""
    key = store.key(slug, LINEAGES)

    def write(pipe: Any) -> None:
        raw = pipe.hget(key, name)
        pipe.multi()
        if raw and _read(raw).state == RUNNING:
            pipe.hset(store.key(slug, FAILURES), name, json.dumps({"at": at, "agent": agent, "reason": reason}))
            pipe.hdel(store.key(slug, WAITS), name)

    store.redis.transaction(write, key)


def launch_waited(store: Any, slug: str, name: str, reason: str, at: int) -> None:
    key = store.key(slug, WAITS)

    def write(pipe: Any) -> None:
        raw = pipe.hget(key, name)
        previous = cast(dict[str, Any], json.loads(raw) if raw else {})
        since = previous.get("since", previous.get("at", at))
        pipe.multi()
        pipe.hset(key, name, json.dumps({"at": at, "since": since, "reason": reason}))

    store.redis.transaction(write, key)


def launch_recovered(store: Any, slug: str, name: str) -> None:
    """Drop the failed launch and the wait kept for the lineage: an expert of it launched since."""
    store.redis.hdel(store.key(slug, FAILURES), name)
    store.redis.hdel(store.key(slug, WAITS), name)


def launch_failures(store: Any, slug: str) -> dict[str, dict[str, Any]]:
    """The last failed launch of each running lineage that has had none succeed since, by lineage id."""
    return _beside(store, slug, FAILURES)


def launch_waits(store: Any, slug: str) -> dict[str, dict[str, Any]]:
    return {name: {"at": row["at"], "reason": row["reason"]} for name, row in _beside(store, slug, WAITS).items()}


def launch_waits_durable(store: Any, slug: str) -> dict[str, dict[str, Any]]:
    return _beside(store, slug, WAITS)


def _beside(store: Any, slug: str, kept: str) -> dict[str, dict[str, Any]]:
    """What a hash keeps beside the running lineages, by lineage id. The set of the running ids bounds the read, so
    a row kept before its lineage ended is no longer read."""
    names: list[str] = sorted(store.redis.smembers(store.key(slug, ACTIVE)))
    raws: list[str | None] = store.redis.hmget(store.key(slug, kept), names) if names else []
    return {name: json.loads(raw) for name, raw in zip(names, raws) if raw}


def closing(store: Any, slug: str) -> list[Lineage]:
    """The lineages that ended on a mission proof and whose closing steps are still owed, in the order of their
    ids. The set of their ids bounds the read."""
    return sorted(_indexed(store, slug, CLOSING), key=lambda row: (len(row.id), row.id))


def closed(store: Any, slug: str, name: str) -> None:
    """Record that the closing steps of a completed lineage finished."""
    store.redis.srem(store.key(slug, CLOSING), name)


def every(store: Any, slug: str) -> list[Lineage]:
    """Every lineage the swarm ever started, in the order of their ids, each read by its id. For a check an operator
    runs: code that runs every pass reads the running ones."""
    count = int(store.redis.get(store.key(slug, SEQUENCE)) or "0")
    names = [naming.seat_label(expert_launch.LANE, number + 1) for number in range(count)]
    raws: list[str | None] = store.redis.hmget(store.key(slug, LINEAGES), names) if names else []
    return [_read(raw) for raw in raws if raw]


def _end(
    store: Any, slug: str, name: str, change: Callable[[Lineage], Lineage], proof: str, report: bool = False
) -> Lineage:
    from scripts import seat_priority

    key = store.key(slug, LINEAGES)

    def write(pipe: Any) -> Lineage:
        raw = pipe.hget(key, name)
        if not raw:
            raise SwarmError(f"swarm {slug} has no expert lineage {name}")
        found = _read(raw)
        if found.state != RUNNING:
            raise SwarmError(f"expert lineage {name} is {found.state}, not {RUNNING}")
        ended = change(found)
        pipe.multi()
        pipe.hset(key, name, _dump(ended, raw))
        pipe.srem(store.key(slug, ACTIVE), name)
        if proof:
            pipe.hset(store.key(slug, PROOFS), name, proof)
        if proof or report:
            pipe.sadd(store.key(slug, CLOSING), name)
        return ended

    ended = store.redis.transaction(write, key, value_from_callable=True)
    seat_priority.forget_owner(store.redis, f"{slug}/{name}")
    return ended
