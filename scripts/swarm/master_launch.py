"""Bring a swarm master online from the operator's terminal: reopen the last master's own conversation or start a new one."""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts import agent_choice
from scripts.handoff import transfers
from scripts.inbox.seats import seat_address
from scripts.swarm import (
    affinity,
    capacity,
    effort_range,
    launch_check,
    master_fallback,
    master_lock,
    master_move,
    master_start,
    model_pick,
    operator_grace,
    seat_heads,
    seat_spawn,
    spawn_counts,
    swarm_priority,
    take_master,
)
from scripts.swarm.execution import relaunched_at
from scripts.swarm.resume import blocker
from scripts.swarm.snapshot import ledger_source
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmError
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm.tick import SUSPECT, placed_record, primed
from scripts.swarm_v2 import front_door, master_fill
from scripts.swarm_v2 import masters as master_seats

LAST, NEW, REPLACE = "last", "new", "replace"
FORCED = "forced"
STARTER = "master up"
ANSWERS = {"1": LAST, LAST: LAST, "2": NEW, NEW: NEW}
QUESTION = (
    "  1) bring back the last master with its own conversation\n"
    "  2) start a new master that reads the seat handoff, recap and learned notes"
)
CHOOSE = "Choose 1 or 2: "
ASKS = 3
OFFER = "Start a new master instead? [y/N] "
NONE_RECORDED = "no earlier master is recorded"
RESUMED = (
    "The operator brought you back with agentihooks swarm {slug} master up as {name}, the master of this swarm. "
    "Time passed and other agents may have moved the work. Before acting, read your inbox and the items you need one "
    "at a time with agentihooks ledger --slug {slug} get tasks/<id> and agentihooks ledger --slug {slug} tasks, "
    "never {ledger}, then continue as master."
)
RECORD_FIELDS = {f.name for f in fields(AgentRecord)}
LEAD_STARTING = ("starting", SUSPECT)
OCCUPIED = "the front door seat {seat} is held by the live {name}, so no new master takes it"
STARTING = (
    "the front door master {name} is {state} and every master seat is held (master seat count {count}), so no "
    "other master starts; "
    "raise the count with set masters=N, or run master up --replace to retire it first"
)

ONLY_TYPED = "only the operator's own master up --replace, typed in a terminal, ends the stand in"
TERMINAL = Path("/dev/tty")
KEPT = "the start of master {name} failed while its session may be running, so its record stays starting: {error}"


@dataclass(frozen=True)
class Launched:
    master: str
    pane: str
    seat: str
    choice: str


@dataclass(frozen=True)
class Previous:
    agent: AgentRecord
    ran_at: int


def last_master(store, slug):
    """The newest master of the swarm, from the agent registry or the swarm history."""
    return getattr(_previous(store, slug), "agent", None)


def _previous(store, slug):
    current = [Previous(a, a.started_at) for a in store.agents(slug) if a.lane == MASTER]
    names = {p.agent.name for p in current}
    history = [json.loads(row) for row in store.redis.lrange(store.key(slug, "history"), 0, -1)]
    ended = [
        Previous(_ended(store, slug, row), row["ended_at"])
        for row in history
        if row.get("lane") == MASTER and row["name"] not in names
    ]
    return max(current + ended, key=lambda p: (p.agent.launched_at or p.agent.started_at, p.ran_at), default=None)


def _ended(store: RedisStore, slug: str, row: dict[str, Any]) -> AgentRecord:
    """A retired master from its history row, as its recorded execution when the row names one, so its generation
    and runtime identity match the registry a resume writes to."""
    agent = AgentRecord(**{k: v for k, v in row.items() if k in RECORD_FIELDS})
    if not agent.execution_id:
        return agent
    execution = store.execution_or_none(slug, agent.execution_id)
    return execution if execution is not None and execution.seat == agent.seat else agent


def describe(previous):
    if previous is None:
        return "No earlier master is recorded for this swarm."
    at = datetime.fromtimestamp(previous.ran_at / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"Last master: {previous.agent.name} on {previous.agent.harness or 'an unknown harness'}, last ran {at}"


def _answer(ask, question):
    try:
        return ask(question).strip().lower()
    except EOFError as exc:
        raise SwarmError("no answer on standard input; pass --last or --new") from exc


def _choose(ask):
    for _ in range(ASKS):
        found = ANSWERS.get(_answer(ask, CHOOSE))
        if found:
            return found
    raise SwarmError(f"no clear answer after {ASKS} tries; pass --last or --new")


def _profile(config):
    return config.lanes.get(MASTER, {}).get("profile") or DEFAULT_PROFILES[MASTER]


def _why(previous: Previous | None, config: Any, live: set[str]) -> str:
    if previous is None:
        return NONE_RECORDED
    if previous.agent.name in live:
        return "it is still running"
    if not previous.agent.harness:
        return "its harness is not recorded"
    agent = replace(previous.agent, profile=previous.agent.profile or _profile(config))
    return blocker(agent, config.repo)


def _resume(store: RedisStore, slug: str, runtime: Any, at: int, previous: Previous) -> Launched:
    config = store.ensure_code(slug)
    seat = previous.agent.seat or seat_address(slug, MASTER)
    agent = replace(
        previous.agent,
        task=previous.agent.task or MASTER,
        seat=seat,
        profile=previous.agent.profile or _profile(config),
    )
    text = RESUMED.format(slug=slug, name=agent.name, ledger=ledger_source(slug))
    placed = None
    try:
        placed = runtime.resume(config, agent, text)
        store.seats.occupy(seat, agent.name, at)
        record = replace(
            placed_record(agent, placed),
            harness=placed.harness or agent.harness,
            account=placed.account or agent.account,
            profile=placed.profile or agent.profile,
            model=placed.model or agent.model,
            effort=placed.effort or agent.effort,
            launched_at=relaunched_at(agent, placed.launched_at or at),
            idle_ticks=0,
        )
        spawn_counts.record(store, slug, record.harness, record.name, record.launched_at)
        store.revive_agent(slug, record)
    except Exception as exc:
        from scripts.swarm import lease

        if placed is not None:
            runtime.retire(replace(agent, pane_id=placed.pane_id))
        current = seat_spawn.admitted_record(store, slug, agent)
        if not seat_spawn.may_live(store, slug, runtime, current, exc, False, lease.now_ms(store)):
            store.seats.record_exit(agent.name, seat, "its resumed record was refused")
            store.drop_agent(slug, agent.name)
            swarm_priority.master_settled(store, slug, agent, seated=False)
        raise
    swarm_priority.master_settled(store, slug, record, seated=True)
    return Launched(record.name, record.pane_id, seat, LAST)


def fill(saved: dict[str, Any], config: Any, front: bool = True) -> dict[str, Any]:
    """A saved launch with its empty keys filled: master profile, affinity or open seat harness, frontier model."""
    harness = saved.get("harness") or affinity.desired(config) or _open_seat()
    defaults = {"profile": _profile(config)}
    kept = {key: value for key, value in saved.items() if value}
    if harness not in effort_range.EFFORTS:
        return {**defaults, **kept}
    pick = model_pick.master(config, harness)
    effort = effort_range.clamp(harness, pick.effort, effort_range.master(front))
    return {**defaults, "harness": harness, "model": pick.model, **kept, "effort": effort}


def _open_seat():
    harness, reason = agent_choice.choose("", dict(os.environ))
    return "" if reason == agent_choice.ALL_FULL else harness


def _filled(task: dict[str, Any], config: Any) -> dict[str, Any]:
    front = front_door.holds(config.slug, task.get("seat", ""))
    if "launch_assignment" in task:
        task = {**task, "launch_assignment": fill(task["launch_assignment"], config, front)}
    envelope = task.get("handoff_envelope") or {}
    if task.get("handoff") or envelope.get("launch"):
        task = {**task, "handoff_envelope": {**envelope, "launch": fill(envelope.get("launch") or {}, config, front)}}
    return task


def _new(store: RedisStore, slug: str, runtime: Any, at: int, forced: bool) -> Launched:
    config = store.ensure_code(slug)
    name = store.next_name(slug, MASTER, at)
    record = AgentRecord(name, MASTER, MASTER, started_at=at, state="starting", seat=seat_address(slug, MASTER))
    pending = master_start.read(store, slug)
    store.put_agent(slug, record)
    spawning = False
    placed = None
    try:
        store.seats.occupy(record.seat, name, at)
        transfer = transfers.attach(store, slug, record)
        task = {"id": MASTER, "handoff": store.handoff(slug, MASTER), "peer": store.peer(slug), "transfer": transfer}
        task = _filled(primed(store, slug, record.seat, task), config)
        task = {**task, "forced": True} if forced else task
        master_start.begin(store, slug, name, task, at)
        affinity.handed_off(store, slug)
        capacity.feed_spent(runtime, store, at)
        if reader := getattr(runtime, "quota_capacity", None):
            reader(config, store.agents(slug), at / 1000)
        spawning = True
        placed = runtime.spawn(config, MASTER, name, task)
    except Exception as exc:
        from scripts.swarm import lease

        current = seat_spawn.admitted_record(store, slug, record)
        if spawning and seat_spawn.may_live(
            store, slug, runtime, current, exc, placed is not None, lease.now_ms(store)
        ):
            store.redis.hdel(store.key(slug, "launch-assignments"), MASTER)
            raise SwarmError(KEPT.format(name=name, error=exc)) from exc
        transfers.failed(store, slug, record)
        store.drop_agent(slug, name)
        swarm_priority.master_settled(store, slug, record, seated=False)
        affinity.failed(store, slug, str(exc))
        if pending:
            master_start.save(store, slug, pending)
        else:
            store.redis.delete(store.key(slug, "master-start"))
        raise SwarmError(f"the new master could not start: {exc}") from exc
    affinity.placed(store, slug, placed.harness)
    occupant = store.execution_occupants(slug).get(record.seat)
    record = placed_record(occupant if occupant and occupant.name == name else record, placed)
    reported = runtime.reported(record)
    spawn_counts.completed(store, slug, record, runtime)
    store.put_agent(slug, replace(record, state="working" if reported else "starting"))
    swarm_priority.master_settled(store, slug, record, seated=True)
    launch_check.begin(store, slug, record, at)
    if reported:
        store.redis.delete(store.key(slug, "master-start"))
        store.clear_handoff(slug, MASTER)
    store.redis.hdel(store.key(slug, "launch-assignments"), MASTER)
    return Launched(name, record.pane_id, record.seat, FORCED if forced else NEW)


def _front_doors(store: RedisStore, slug: str, live: set[str]) -> list[AgentRecord]:
    listed = store.agents(slug)
    return [
        a for a in listed if master_seats.is_lead(slug, a) and a.name in live and not seat_heads.superseded(a, listed)
    ]


def _starting_leads(store, slug):
    return [a for a in store.agents(slug) if master_seats.is_lead(slug, a) and a.state in LEAD_STARTING]


def _long_silent(store: RedisStore, slug: str, agent: AgentRecord, live: set[str], at: int) -> bool:
    """Whether a suspect front door master is not live and its own hooks last beat before the master fallback's window,
    so it no longer holds its seat against a new master."""
    if agent.state != SUSPECT or agent.name in live:
        return False
    beat = master_start.beat_at(store, slug, agent)
    return 0 < beat <= at - master_fallback.minutes(os.environ) * 60_000


def _free_seat(store, slug, live):
    taken = master_fill.taken_seats(store, slug, live)
    return next(
        index for index in range(2, len(taken) + 3) if seat_address(slug, master_seats.seat(index)) not in taken
    )


def _beside(store: RedisStore, slug: str, runtime: Any, at: int, live: set[str]) -> Launched:
    """A new master next to a live front door takes the lowest free master seat, so its seat and title are its own."""
    config = store.ensure_code(slug)
    index = _free_seat(store, slug, live)
    seat_name = master_seats.seat(index)
    seats = max(master_seats.MasterSeats(store.redis).count(slug), index)

    def prepare(record: AgentRecord) -> dict[str, Any]:
        transfer = transfers.attach(store, slug, record, seat=record.seat)
        task = {"id": seat_name, "handoff": store.handoff(slug, seat_name), "masters": seats, "transfer": transfer}
        return _filled(primed(store, slug, record.seat, task), config)

    try:
        record = master_fill.place(slug, config, store, runtime, seat_name, at, prepare)
    except seat_spawn.SeatFailed as failed:
        raise SwarmError(f"the new master could not start: {failed.error}") from failed.error
    return Launched(record.name, record.pane_id, record.seat, NEW)


def _fresh(
    store: RedisStore,
    slug: str,
    runtime: Any,
    at: int,
    live: set[str],
    replace_live: bool = False,
    forced: bool = False,
) -> Launched:
    """Start a new master under the swarm's master launch lock, refusing while another starter holds it."""
    with master_lock.held(store, slug, STARTER) as refused:
        if refused:
            raise SwarmError(refused)
        return _start_fresh(store, slug, runtime, at, live, replace_live, forced)


def _start_fresh(
    store: RedisStore, slug: str, runtime: Any, at: int, live: set[str], replace_live: bool, forced: bool
) -> Launched:
    from scripts.swarm import tick_master

    tick_master.finish_dead_starting(store, slug, runtime, at)
    front = _front_doors(store, slug, live)
    starting = [a for a in _starting_leads(store, slug) if not _long_silent(store, slug, a, live, at)]
    leads = front or starting
    if leads and not replace_live:
        count = master_seats.MasterSeats(store.redis).count(slug)
        if _free_seat(store, slug, live) > count:
            raise SwarmError(STARTING.format(name=leads[0].name, state=leads[0].state, count=count))
        _on_master_hive(store, slug, at, False)
        return _beside(store, slug, runtime, at, live)
    ends_stand_in = _on_master_hive(store, slug, at, True, replace_live and not forced)
    operator_grace.refuse(store, slug, front, live, at)
    take_master.retired(store, slug, runtime, front + [a for a in starting if a.name not in live])
    seat = seat_address(slug, MASTER)
    if (occupant := _seat_occupant(store, seat)) in runtime.live_names():
        raise SwarmError(OCCUPIED.format(seat=seat, name=occupant))
    for name in master_move.supersede(store, slug, live, at):
        print(f"took the front door seat from silent master {name}", file=sys.stderr)
    if ends_stand_in:
        from scripts.swarm_v2 import stand_in

        stand_in.end(store.redis, slug, at)
    return _new(store, slug, runtime, at, forced)


def _seat_occupant(store: Any, seat: str) -> str:
    """The name holding ``seat`` in the seat registry, empty when nobody holds it."""
    return store.seats.occupant(seat).occupant


def _on_master_hive(store: RedisStore, slug: str, at: int, front: bool, replaces: bool = False) -> bool:
    """Refuse to start a master on this host unless the swarm's master hive list gives it to that master's seat and,
    for the front door, no stand in holds it. Whether the start must end the stand in first: only a replace order the
    operator typed passes one, and only where this host may take the seat without it."""
    from scripts.hive import placement
    from scripts.hive.launch import loaded_hives
    from scripts.swarm.commands import hive_id
    from scripts.swarm_v2 import stand_in

    listed = store.config(slug).master_hives
    home = stand_in.front_home(store.redis, slug) if front else None
    if not (listed or home):
        return False
    hives, host = loaded_hives(store), hive_id()
    refused = placement.master_home_refusal(hives, listed, host, at, front, home)
    ends = bool(home and refused)
    if ends:
        if not (replaces and _typed(store)):
            raise SwarmError(f"{refused}; {ONLY_TYPED}")
        refused = placement.master_home_refusal(hives, listed, host, at, front)
    if refused:
        raise SwarmError(refused)
    return ends


def _typed(store: RedisStore) -> bool:
    """Whether the operator typed this command at a terminal. The forced runner of critical mode runs master up
    --replace under no agent name either, but in a session of its own, which has no terminal."""
    from scripts.gates.base import Who
    from scripts.swarm import clearance

    try:
        with TERMINAL.open():
            return clearance.is_operator(store, Who.from_env())
    except OSError:
        return False


def _front_taken(store: RedisStore, slug: str, last: str, live: set[str], at: int) -> str:
    """Why the front door is not free for ``last``, the last master: a master is live in it, or one, ``last`` included,
    may still be starting there. Empty when it is free."""
    if front := _front_doors(store, slug, live):
        return f"the front door master {front[0].name} is live"
    for lead in _starting_leads(store, slug):
        gone = _long_silent(store, slug, lead, live, at) or master_start.dead(lead, live, at)
        if not gone and (lead.name != last or lead.state != SUSPECT):
            return f"the front door master {lead.name} is {lead.state}"
    return ""


def _bring_back(store: RedisStore, slug: str, runtime: Any, at: int) -> Launched | str:
    """Resume the last master under the swarm's master launch lock, or say why it cannot. Who holds the master seats is
    read inside the lock, because another starter may have run since the operator was asked."""
    with master_lock.held(store, slug, STARTER) as refused:
        if refused:
            raise SwarmError(refused)
        live, previous = runtime.live_names(), _previous(store, slug)
        why = _why(previous, store.config(slug), live)
        if previous is None or why:
            return why
        if taken := _front_taken(store, slug, previous.agent.name, live, at):
            return taken
        _on_master_hive(store, slug, at, front_door.holds(slug, previous.agent.seat))
        try:
            with master_move.restored(store, slug, previous.agent, at):
                return _resume(store, slug, runtime, at, previous)
        except Exception as exc:
            return f"resume did not start: {exc}"


def up(
    store: RedisStore,
    slug: str,
    runtime: Any,
    at: int,
    choice: str,
    ask: Callable[[str], str],
    say: Callable[[str], None],
) -> Launched:
    """Launch the chosen master; ask last or new when no choice is given. Refuses beside a live master only when
    every counted master seat is held: a new master takes a free counted seat beside a live front door, and a
    replacing one retires the front door first. A forced one replaces and launches where no quota floor refuses it."""
    replace_live = choice in (REPLACE, FORCED)
    forced = choice == FORCED
    choice = NEW if replace_live else choice
    live = runtime.live_names()
    previous = _previous(store, slug)
    asked = not choice
    if asked:
        say(describe(previous))
        say(QUESTION)
        choice = _choose(ask)
    if choice == NEW:
        return _fresh(store, slug, runtime, at, live, replace_live, forced)
    why = _bring_back(store, slug, runtime, at)
    if not isinstance(why, str):
        return why
    if not asked:
        raise SwarmError(f"the last master cannot be resumed: {why}; run master up --new for a new master")
    say(f"The last master cannot be resumed: {why}")
    if _answer(ask, OFFER) not in ("y", "yes"):
        raise SwarmError("no master started")
    return _fresh(store, slug, runtime, at, live)
