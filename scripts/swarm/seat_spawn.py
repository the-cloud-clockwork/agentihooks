"""Spawn one named seat of a swarm, the master or the dispatcher, behind the session slot and host checks."""

import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from scripts.inbox.seats import seat_address
from scripts.swarm import seat_classes, spawn_counts, tenure
from scripts.swarm.naming import TYPES
from scripts.swarm.store import AgentRecord


class SeatFailed(Exception):
    def __init__(self, record: AgentRecord, error: Any, spawned: bool = False, after_ms: int = 0) -> None:
        super().__init__(str(error))
        self.record, self.error, self.spawned, self.after_ms = record, error, spawned, after_ms


def no_slot(config, runtime, what: str) -> str:
    return "" if runtime.has_capacity(config) else f"no session slot for the {what}, waiting"


def placed_elsewhere(runtime, lane: str, task: dict) -> str:
    refuses = getattr(runtime, "placement_refusal", None)
    return refuses(lane, task) if refuses else ""


def host_hold(slug: str, store, now_ms: int, what: str) -> str:
    from scripts.swarm import tick

    host = tick._host_full(slug, store, now_ms)
    return tick._hold(slug, store, f"holding the {what} spawn: {host}") if host else ""


def swarm_hold(slug: str, store: Any, what: str, lane: str = "dispatch", member: str = "") -> str:
    from scripts import seat_priority
    from scripts.swarm import lease, swarm_priority

    request = seat_priority.Request(f"{slug}/{member or what}", lane)
    held = swarm_priority.hold(store, slug, request, lease.now_ms(store))
    return f"the {what} waits: {held}" if held else ""


def room_refused(error: BaseException) -> bool:
    from scripts.hive.placement import HAS_ROOM, LOCAL_FULL, MASTER_HIVE_WAIT, NO_MASTER_LOGIN, SLAVE_LOGIN_WAIT
    from scripts.swarm.tick import SpawnError

    marks = (
        rf"no hive for \S+ {HAS_ROOM}: |(?:no hive {HAS_ROOM})?{re.escape(LOCAL_FULL)}|{re.escape(MASTER_HIVE_WAIT)}"
        rf"|{re.escape(NO_MASTER_LOGIN)}|{re.escape(SLAVE_LOGIN_WAIT)}|{re.escape(seat_classes.NO_ROOM)}"
        rf"|{re.escape(seat_classes.NO_HIVE)}|swarm max agents: |swarm admission turn lapsed"
    )
    return isinstance(error, SpawnError) and re.match(marks, str(error)) is not None


def may_live(
    store: Any, slug: str, runtime: Any, record: AgentRecord, error: BaseException, spawned: bool, after_ms: int
) -> bool:
    """Whether a session whose spawn call raised may still be running. A start never bound to a process whose hive
    answered it ended is dead, whatever an older report still names; a reopened session keeps its execution, so it is
    not judged by that answer. Otherwise the runtime's own live names answer at once.
    Missing from there, a session known to be on this very host is proven dead only by this host's own process
    list; one known to be on another hive, only by that hive's own report, observed after the launch call ended,
    naming others but not it. With no machine known, a spawn call that itself returned a placement opened a
    session whatever the error says, so it may be alive; otherwise see no_machine_may_live."""
    try:
        host = record.runtime_target.get("host_id") or record.hive
        if host and record.execution_id and not record.launched_at and reaped(store, slug, record, host):
            return False
        if record.name in runtime.live_names():
            return True
        from scripts.swarm.commands import hive_id

        if host:
            if host == hive_id():
                from scripts.terminate_agent import sessions

                return any(session.name == record.name for session in sessions())
            from scripts.hive.reports import Reports

            return not Reports(store.redis).leaves_out(record, after_ms)
        if spawned:
            return True
        return no_machine_may_live(store, slug, record, error)
    except Exception as exc:
        print(f"could not tell whether {record.name} is alive: {exc}", file=sys.stderr)
        return True


def reaped(store: Any, slug: str, record: AgentRecord, hive: str) -> bool:
    """Whether the hive answered that it ended the process of this very execution. An order to end it that has no answer
    yet is waited for, at most three heartbeats, since a hive reads its orders once each heartbeat."""
    from scripts.hive import launch, orders, registry

    sent, order = orders.Orders(store.redis), launch.reap_id(slug, record.execution_id, record.generation)
    if not store.redis.hexists(sent.command_receipt(hive, order), "sent"):
        return False
    for _ in range(3 * registry.BEAT_SECONDS):
        if ack := sent.command_ack(hive, order):
            return ack.status == orders.DONE and "pid" in ack.target
        time.sleep(1)
    return False


def no_machine_may_live(store: Any, slug: str, record: AgentRecord, error: BaseException) -> bool:
    """Whether a launch no admission ever wrote a machine for may still be alive. No admission means no hive opened
    a session, so the launch is dead, except when the error, or something in its cause chain, says the swarm itself
    could not see: a store that stayed silent, was unreachable, or timed out, or a spawn path answer that is itself
    ambiguous or pending. It is also may be alive when the store cannot be asked again right now, the same as a
    launch whose admission could not be read when it failed."""
    import subprocess

    from scripts.storage.errors import StoreError
    from scripts.swarm.store import Unreachable
    from scripts.swarm.tick import SpawnError

    blind = (StoreError, Unreachable, TimeoutError, ConnectionError, subprocess.TimeoutExpired)
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, blind) or (isinstance(cause, SpawnError) and cause.status in ("ambiguous", "pending")):
            return True
        cause = cause.__cause__
    try:
        next((agent for agent in store.agents(slug) if agent.name == record.name), None)
    except Exception:
        return True
    return False


def admitted_record(store: Any, slug: str, record: AgentRecord) -> AgentRecord:
    """The agent's record as the store holds it now, which a hive's own admission may have grown with its hive and
    host before this launch failed; the given record when the store names nothing more or cannot be read."""
    try:
        return next((agent for agent in store.agents(slug) if agent.name == record.name), record)
    except Exception:
        return record


def place(slug: str, config, store, runtime, lane: str, now_ms: int, prepare: Callable[[AgentRecord], dict]):
    """Name, record and launch the lane's seat; prepare(record) returns the task its prompt is built from. A failure
    raises SeatFailed with the record still stored, so the caller settles what it began before dropping it."""
    return place_seat(slug, config, store, runtime, Seat(lane, TYPES[lane]), now_ms, prepare)


@dataclass(frozen=True)
class Seat:
    lane: str
    name: str


@tenure.write()
def place_seat(
    slug: str,
    config: Any,
    store: Any,
    runtime: Any,
    seat: Seat,
    now_ms: int,
    prepare: Callable[[AgentRecord], dict[str, Any]],
) -> tuple[AgentRecord, Any]:
    """place for a named seat of a lane, such as a master seat after the lead. It is one write of the step that runs it:
    once begun it ends whole, since half of it leaves a running agent nobody recorded."""
    from scripts.swarm import lease, tick

    lane, name = seat.lane, store.next_name(slug, seat.lane, now_ms)
    record = AgentRecord(name, lane, seat.name, started_at=now_ms, state="starting", seat=seat_address(slug, seat.name))
    placed = None
    try:
        if lane in ("master", "slave"):
            store.put_agent(slug, record)
        else:
            from scripts import seat_priority
            from scripts.hub.admission import SwarmTurn
            from scripts.swarm import swarm_priority

            request = seat_priority.Request(f"{slug}/{seat.name}", lane)
            with SwarmTurn(store, slug) as swarm:
                if held := swarm.busy() or swarm_priority.hold(store, slug, request, now_ms):
                    raise tick.SpawnError(f"swarm max agents: {held}", "unavailable")
                store.put_agent(slug, record)
                swarm_priority.started(store, slug, request)
                if not swarm.leave():
                    raise tick.SpawnError("swarm admission turn lapsed", "unavailable")
        store.seats.occupy(record.seat, name, now_ms)
        placed = runtime.spawn(config, lane, name, prepare(record))
        from scripts.swarm_v2.runtime import codex

        admitted = codex.admit_legacy(store, slug, tick.placed_record(record, placed), runtime)
        placed = replace(placed, execution=admitted) if admitted.execution_id else placed
        spawn_counts.completed(store, slug, admitted, runtime)
    except Exception as exc:
        tick._release_hive_launch(slug, store, record)
        current = admitted_record(store, slug, record)
        raise SeatFailed(current, exc, spawned=placed is not None, after_ms=lease.now_ms(store)) from exc
    tick._spend_local(store, admitted, now_ms)
    return record, placed
