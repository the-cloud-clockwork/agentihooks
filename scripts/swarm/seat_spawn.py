"""Spawn one named seat of a swarm, the master or the dispatcher, behind the session slot and host checks."""

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from scripts.inbox.seats import seat_address
from scripts.swarm import spawn_counts
from scripts.swarm.naming import TYPES
from scripts.swarm.store import AgentRecord


class SeatFailed(Exception):
    def __init__(self, record: AgentRecord, error: Any, spawned: bool = False) -> None:
        super().__init__(str(error))
        self.record, self.error, self.spawned = record, error, spawned


def no_slot(config, runtime, what: str) -> str:
    return "" if runtime.has_capacity(config) else f"no session slot for the {what}, waiting"


def placed_elsewhere(runtime, lane: str, task: dict) -> str:
    refuses = getattr(runtime, "placement_refusal", None)
    return refuses(lane, task) if refuses else ""


def host_hold(slug: str, store, now_ms: int, what: str) -> str:
    from scripts.swarm import tick

    host = tick._host_full(slug, store, now_ms)
    return tick._hold(slug, store, f"holding the {what} spawn: {host}") if host else ""


def room_refused(error: BaseException) -> bool:
    from scripts.hive.placement import HAS_ROOM, LOCAL_FULL, MASTER_HIVE_WAIT, NO_MASTER_LOGIN, SLAVE_LOGIN_WAIT
    from scripts.swarm.tick import SpawnError

    marks = (
        rf"no hive for \S+ {HAS_ROOM}: |(?:no hive {HAS_ROOM})?{re.escape(LOCAL_FULL)}|{re.escape(MASTER_HIVE_WAIT)}"
        rf"|{re.escape(NO_MASTER_LOGIN)}|{re.escape(SLAVE_LOGIN_WAIT)}"
    )
    return isinstance(error, SpawnError) and re.match(marks, str(error)) is not None


def may_live(store: Any, runtime: Any, record: AgentRecord, after_ms: int) -> bool:
    """Whether a session whose spawn call raised may still be running. The runtime's own live names answer at once.
    Missing from there, the name is proven dead only by this host's own process list for a session with no named
    hive, or by a report of the hive it names, observed after the launch call ended, that names others but not it.
    Anything else, including a runtime that cannot tell, counts as may be alive."""
    try:
        if record.name in runtime.live_names():
            return True
        host = record.runtime_target.get("host_id") or record.hive
        if not host:
            from scripts.terminate_agent import sessions

            return any(session.name == record.name for session in sessions())
        from scripts.hive.reports import Reports

        return not Reports(store.redis).leaves_out(record, after_ms)
    except Exception as exc:
        print(f"could not tell whether {record.name} is alive: {exc}", file=sys.stderr)
        return True


def place(slug: str, config, store, runtime, lane: str, now_ms: int, prepare: Callable[[AgentRecord], dict]):
    """Name, record and launch the lane's seat; prepare(record) returns the task its prompt is built from. A failure
    raises SeatFailed with the record still stored, so the caller settles what it began before dropping it."""
    return place_seat(slug, config, store, runtime, Seat(lane, TYPES[lane]), now_ms, prepare)


@dataclass(frozen=True)
class Seat:
    lane: str
    name: str


def place_seat(
    slug: str,
    config: Any,
    store: Any,
    runtime: Any,
    seat: Seat,
    now_ms: int,
    prepare: Callable[[AgentRecord], dict[str, Any]],
) -> tuple[AgentRecord, Any]:
    """place for a named seat of a lane, such as a master seat after the lead."""
    from scripts.swarm import tick

    lane, name = seat.lane, store.next_name(slug, seat.lane, now_ms)
    record = AgentRecord(name, lane, seat.name, started_at=now_ms, state="starting", seat=seat_address(slug, seat.name))
    store.put_agent(slug, record)
    placed = None
    try:
        store.seats.occupy(record.seat, name, now_ms)
        placed = runtime.spawn(config, lane, name, prepare(record))
        from scripts.swarm_v2.runtime import codex

        admitted = codex.admit_legacy(store, slug, tick.placed_record(record, placed), runtime)
        placed = replace(placed, execution=admitted) if admitted.execution_id else placed
        spawn_counts.completed(store, slug, admitted, runtime)
    except Exception as exc:
        tick._release_hive_launch(slug, store, record)
        raise SeatFailed(record, exc, spawned=placed is not None) from exc
    tick._spend_local(store, admitted, now_ms)
    return record, placed
