# pyright: reportUnusedFunction=false, reportUnusedClass=false
"""The master and dispatcher seat steps of the tick pass, run at their four sites in today's order."""

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from importlib import import_module
from types import SimpleNamespace
from typing import Any

from scripts.swarm import (
    dispatch_seat,
    launch_lines,
    lifetime,
    master_alarm,
    master_lock,
    master_prompt_stall,
    master_refusals,
    master_stall,
    master_wake,
    operator_grace,
    swarm_priority,
    tick_master,
)
from scripts.swarm.execution import relaunched_at
from scripts.swarm.ledger_client import LedgerOffline
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmError
from scripts.swarm_v2 import finished_seats, master_scale, master_seat_alarm, stand_in
from scripts.tick import engine, registry, steps
from scripts.tick.deadline import Deadline
from scripts.tick.engine import SLOW
from scripts.tick.ports.contracts import Coordination
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Domain, Lane
from scripts.tick.steps import CallStep, Left, budgets, hold, pass_domains, tasks

__all__ = [
    "DISPATCH",
    "MASTERS",
    "RAISED",
    "SEATS",
    "STEPS",
    "WATCH",
]

Get = Callable[[str], Any]
MASTERS = "masters"
SEATS = "master seats"
DISPATCH = "dispatch seat"
WATCH = "master watch"
RAISED = "raised"
BOX = "box"
STARTER = "tick master"
STAND_IN_ACTS = "{seat} acts as front door, so no line that waits at the front door seat is told as master down"
QUIET_STATES = frozenset({"stopped", "stopping"})
SEAT: Any = SimpleNamespace(
    dispatch_seat=dispatch_seat,
    lifetime=lifetime,
    master_alarm=master_alarm,
    master_prompt_stall=master_prompt_stall,
    master_scale=master_scale,
    master_seat_alarm=master_seat_alarm,
    master_stall=master_stall,
    master_wake=master_wake,
    tick_master=tick_master,
)


def _held(call: Callable[[Any, Get], Any]) -> Callable[[Any, Get], Any]:
    """Wrap ``call`` to hold the exception it raises, so only the steps that need it stay shut."""

    def run(tick: Any, get: Get) -> Any:
        box = get(BOX)
        try:
            return call(tick, get)
        except (Left, LedgerOffline):
            return []
        except (Exception, SystemExit) as exc:
            hold(box, exc)
            return []

    return run


def _master_wake(tick: Any, get: Get) -> Any:
    if get("config").state in QUIET_STATES:
        return []
    return tick.skip_refused(SEAT.master_wake.run, get("slug"), get("store"), get("runtime"), get("doc"), get("now_ms"))


def _retire_idle_master(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        SEAT.lifetime.retire_idle_master,
        get("slug"),
        get("store"),
        get("ledger"),
        get("runtime"),
        get("rows"),
        get("now_ms"),
    )


def _master_stall(tick: Any, get: Get) -> Any:
    return tasks.stall_writes(
        tick.skip_refused(
            SEAT.master_stall.stalls,
            get("slug"),
            get("config"),
            get("store"),
            get("ledger"),
            get("runtime"),
            get("now_ms"),
        )
    )


def _prompt_stall(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        SEAT.master_prompt_stall.run,
        get("slug"),
        get("config"),
        get("store"),
        get("ledger"),
        get("runtime"),
        get("now_ms"),
    )


def _master_down_step(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        tick._master_down, get("slug"), get("config"), get("store"), get("ledger"), get("runtime"), get("now_ms")
    )


def _tick_master(tick: Any, get: Get) -> Any:
    from scripts.swarm import master_tick_launch

    launch = tick._master if get("config").state == "stopping" else master_tick_launch.start
    return tick.skip_refused(
        SEAT.tick_master.run,
        get("slug"),
        get("store"),
        get("ledger"),
        get("runtime"),
        get("now_ms"),
        lambda: launch(get("slug"), get("config"), get("store"), get("runtime"), get("now_ms")),
        get("doc"),
    )


def _master_scale(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        SEAT.master_scale.run, get("slug"), get("config"), get("store"), get("runtime"), get("doc"), get("now_ms")
    )


def _seat_alarm(tick: Any, get: Get) -> Any:
    return tick.skip_refused(
        SEAT.master_seat_alarm.run, get("slug"), get("store"), get("ledger"), get("runtime"), get("doc")
    )


def _dispatch_seat(tick: Any, get: Get) -> Any:
    """Run the dispatcher seat with the pass's sleeping answer, None when the sleeping step left none."""
    if tick.panic.state(get("store"), get("slug")) is not None:
        return []
    return tick.skip_dropped(
        SEAT.dispatch_seat.run,
        get("slug"),
        get("config"),
        get("store"),
        get("runtime"),
        get("doc"),
        get("now_ms"),
        get("sleeping") if "sleeping" in get(BOX) else None,
    )


def _night_watch_step(tick: Any, get: Get) -> Any:
    from scripts.swarm.health import night_watch

    token = night_watch.PARENT_DEADLINE.set(get("deadline"))
    try:
        return tick.skip_refused(
            tick._night_watch,
            get("slug"),
            get("store"),
            get("ledger"),
            get("runtime"),
            get("doc"),
            get("now_ms"),
            get("sleeping"),
        )
    finally:
        night_watch.PARENT_DEADLINE.reset(token)


def _master_alarm(tick: Any, get: Get) -> Any:
    promoted = SEAT.tick_master.promoted(get("store"), get("slug"))
    return tick.skip_refused(
        SEAT.master_alarm.run, get("slug"), get("store"), get("runtime"), promoted, get("doc"), get("now_ms")
    )


def _woken(slug: Any, config: Any, store: Any, ledger: Any) -> Any:
    worlds, seat = tick.InboxStore(store.redis).worlds(), tick.seat_address(slug, tick.MASTER)
    waiting = [item for world in worlds for item in world.pending_items(seat)]
    if waiting and config.template == tick.priming.TEMPLATE and ledger.closed(slug):
        for world in worlds:
            tick.priming.cancel_master_items(world, slug)
        return False
    return any(tick._operator_line(item) for item in waiting)


def _returned_lines(store: Any, seat: str) -> list[tuple[Any, str]]:
    """The operator lines still open at seat on any hive, each taken one returned to pending, as the inbox that holds
    it now, since a return can move it to another hive, and its id."""
    worlds = tick.InboxStore(store.redis).worlds()
    lines = [(world, item) for world in worlds for item in world.inbox(seat)]
    found = list[tuple[Any, str]]()
    for world, item in lines:
        if item.state in tick.CLOSED or not tick._operator_line(item):
            continue
        moved = item.state != "pending" and world.redirect(item.id, "swarm", seat, tick.REDELIVERED)
        found.append((world.home_store(seat) if moved else world, item.id))
    return found


def _master_down(slug: Any, config: Any, store: Any, ledger: Any, runtime: Any, now_ms: Any) -> Any:
    """Operator lines waiting at a master seat nobody holds: tell the chat once per line, and return any line a dead
    master took but never closed to pending so the next master receives it."""
    live = runtime.live_names()
    masters = [a for a in store.agents(slug) if a.lane == tick.MASTER and a.state != "finished"]
    if config.state == "stopping" or any(
        m.name in live or now_ms - max(m.started_at, m.launched_at) <= tick.STARTUP_GRACE_MS for m in masters
    ):
        return []
    if operator_grace.seats(store, slug, live, now_ms):
        return []
    if (record := stand_in.current(store.redis, slug)).state:
        return [STAND_IN_ACTS.format(seat=record.seat)]
    waiting = _returned_lines(store, tick.seat_address(slug, tick.MASTER))
    told = [(world, i) for world, i in waiting if tick.DOWN_TOLD not in (e.get("event") for e in world.history(i))]
    if not told:
        return []
    text = master_refusals.notice(store, slug, tick.MASTER_DOWN, now_ms)
    try:
        ledger.notify(slug, text)
    except (SwarmError, OSError) as error:
        return [f"master down, the ledger did not take the notice, sending it again on the next pass: {error}"]
    for world, item_id in told:
        world.note(item_id, tick.DOWN_TOLD, "swarm", text, now_ms)
    return [f"master down, told the operator about {len(told)} waiting lines"]


def _night_watch(slug: Any, store: Any, ledger: Any, runtime: Any, doc: Any, now_ms: Any, sleeping: Any) -> Any:
    from scripts.swarm import master_tick_launch
    from scripts.swarm.health import night_watch

    def respawn() -> Any:
        with tick.PLACING:
            if not night_watch.authorized():
                return [night_watch.STALE]
            finished = night_watch.tick_master.finish_dead_starting(store, slug, runtime, now_ms)
            if tick.master_start.read(store, slug).get("alerted"):
                store.redis.delete(store.key(slug, "master-start"))
            return finished + master_tick_launch.start(slug, store.config(slug), store, runtime, now_ms, forced=True)

    return night_watch.run(night_watch.Watch(store, slug, ledger, runtime, doc, now_ms, sleeping, respawn))


class _PassView:
    """A view holding the pass state a tick group site hands its steps."""

    def __init__(self, state: dict[str, object]) -> None:
        """Keep the pass state of the group site."""
        self._state = state

    def read(self, domain: Domain, key: str) -> object | None:
        """Return the pass state under ``key``, nothing for any other domain."""
        return self._state.get(key) if domain == steps.PASS else None


def _run_group(name: str, **state: Any) -> list[str]:
    """Run the registered steps of tick group ``name`` with ``state``, applying their task writes, returning actions.

    Actions of slow lane steps that end after the group returns are printed when they end.
    """
    ctx = tick.Context(tick._PassView(state), tick.Deadline.after(tick.GROUP_BUDGET_S))
    box: Mapping[str, object] = state.get("box", {})
    printing = partial(tick._print_actions, box)
    records = engine.run_group(name, ctx, apply=tick.task_steps.appliers(state), finished=printing)
    tick.steps.note_left(box, records)
    return tick.steps.actions(records)


def _print_actions(box: Mapping[str, object], records: tuple[engine.StepRecord, ...]) -> None:
    """Print each action the handed off steps returned, each step that failed with its error, and the exception a
    held step stored in the pass ``box``, one per line."""
    for action in tick.steps.actions(records):
        print(action)
    for record in records:
        if record.error:
            print(f"slow lane step {record.name} failed: {record.error}")
    if "raised" in box:
        print(f"a slow lane step held {box['raised']!r}")


def _codex_hook_order() -> Any:
    from scripts.targets.codex_target import codex_home, restore_hook_order

    home = codex_home()
    moved = restore_hook_order(home)
    path = (home / "hooks.json").resolve()
    return [f"restored the approved Codex hook order in {path}: {', '.join(moved)}"] if moved else []


CONFIGURED = frozenset({"stopped branch"})
RESUMED = frozenset({"drained resume"})
LISTED = frozenset({"ledger state"})
CONFIG = pass_domains("config")

STEPS = (
    CallStep("master wake", MASTERS, _held(_master_wake), CONFIGURED | LISTED, pass_domains("config", "doc")),
    CallStep(
        "retire idle master", MASTERS, _held(_retire_idle_master), budgets.SPAWN_NEEDS, pass_domains("rows"), lane=SLOW
    ),
    tasks.WriteStep(
        "master stall",
        MASTERS,
        _held(_master_stall),
        writes=frozenset({tasks.STALL}),
        needs=RESUMED,
        reads=CONFIG,
        lane=SLOW,
    ),
    CallStep("prompt stall", MASTERS, _held(_prompt_stall), RESUMED, CONFIG, lane=SLOW),
    CallStep("master down", SEATS, _held(_master_down_step), RESUMED, CONFIG, kept=True, placing=True),
    CallStep(
        "tick master",
        SEATS,
        _held(_tick_master),
        RESUMED,
        pass_domains("config", "doc"),
        kept=True,
        placing=True,
        feature="tick-master-launch-detached",
    ),
    tasks.WriteStep(
        "master scale",
        SEATS,
        _held(launch_lines.launching(_master_scale)),
        writes=frozenset({launch_lines.domain(MASTER)}),
        needs=RESUMED,
        reads=pass_domains("config", "doc"),
        kept=True,
        placing=True,
        feature="master-fill-launch-detached",
    ),
    CallStep(
        "seat alarm",
        SEATS,
        _held(_seat_alarm),
        LISTED,
        pass_domains("doc"),
        kept=True,
        placing=True,
        feature="kept-placing-steps-first-on-the-placement-worker",
    ),
    tasks.WriteStep(
        "dispatch seat",
        DISPATCH,
        _held(launch_lines.launching(_dispatch_seat)),
        writes=frozenset({launch_lines.domain(dispatch_seat.LANE)}),
        needs=RESUMED | {"sleeping", "quota notice"},
        reads=pass_domains("config", "doc", "sleeping"),
        kept=True,
        placing=True,
        feature="dispatch-seat-launch-detached",
    ),
    CallStep(
        "night watch",
        WATCH,
        _held(_night_watch_step),
        LISTED | {"sleeping"},
        pass_domains("doc", "sleeping"),
        writes=frozenset({Domain("night watch marks"), Domain("master records"), Domain("ledger alerts")}),
        lane=SLOW,
        effects=frozenset({"coordination", "ledger", "runtime", "processes", "source_control"}),
        feature="night-watch-worker-freshness",
    ),
    CallStep(
        "master alarm",
        WATCH,
        _held(_master_alarm),
        LISTED,
        pass_domains("doc"),
        lane=SLOW,
        feature="master-outage-notices",
    ),
)


def _slave_seats(tick: Any, get: Get) -> Any:
    from scripts.swarm_v2 import slave_seats

    return tick.skip_refused(
        slave_seats.run,
        get("slug"),
        get("config"),
        get("store"),
        get("runtime"),
        get("doc"),
        get("now_ms"),
        get("ledger"),
    )


SLAVE_SEATS = tasks.WriteStep(
    "slave-seats",
    SEATS,
    launch_lines.launching(_slave_seats),
    needs=RESUMED,
    reads=pass_domains("config", "doc") | {Domain("slave-respawn"), Domain("master-revive")},
    writes=frozenset(
        {
            Domain("slave-respawn"),
            Domain("master-down"),
            Domain("master-revive"),
            launch_lines.domain(SLAVE),
        }
    ),
    lane=Lane("tick"),
    effects=frozenset({"coordination", "inbox", "ledger", "runtime", "processes", "source_control"}),
    feature="slave-seat-launch-detached",
    kept=True,
    placing=True,
)

for _step in (SLAVE_SEATS, *STEPS):
    registry.register(_step)


def _recover_master(slug: Any, config: Any, store: Any, runtime: Any, now_ms: Any) -> Any:
    recorded = [a for a in store.agents(slug) if a.lane == tick.MASTER]
    agents = [a for a in recorded if tick.master_seats.is_lead(slug, a)]
    live = runtime.live_names()
    if any(a.state != "finished" and a.name in live for a in agents):
        return []
    finished = {a.name for a in recorded}
    seat = tick.seat_address(slug, tick.MASTER)
    occupant = store.seats.occupant(seat).occupant
    candidates = []
    for name in sorted(live - finished):
        parsed = tick.parse(name)
        if name == occupant or (parsed and parsed.kind == tick.MASTER and parsed.code == config.code):
            candidates.append(name)  # pyright: ignore[reportUnknownMemberType]
        elif name.startswith(f"{slug}-master-"):
            candidates.append(name)  # pyright: ignore[reportUnknownMemberType]
    candidates = [name for name in candidates if not tick.master_move.superseded(store, slug, name)]  # pyright: ignore[reportUnknownVariableType]
    if not candidates:
        return []
    name = occupant if occupant in candidates else candidates[0]  # pyright: ignore[reportUnknownVariableType]
    record = store.execution_occupants(slug).get(seat)
    if record and record.name == name:
        adopted = replace(
            tick.placed_record(record, runtime.recover(name)),
            account=record.account,
            placement=record.placement,
            route_kind=record.route_kind,
        )
        if record.launched_at:
            adopted = replace(adopted, launched_at=relaunched_at(record, record.started_at))
    else:
        fresh = AgentRecord(name, tick.MASTER, tick.MASTER, started_at=now_ms, seat=seat)  # pyright: ignore[reportUnknownArgumentType]
        adopted = tick.placed_record(fresh, runtime.recover(name))
    store.put_agent(slug, adopted)
    store.names.note(name, retired_at=0)
    for agent in agents:
        if agent.name not in live and agent.state != "finished":
            store.drop_agent(slug, agent.name)
    if occupant != name or store.seats.left(name, seat):
        store.seats.occupy(seat, name, now_ms)
    swarm_priority.master_settled(store, slug, adopted, seated=True)
    return [f"adopted live master {name}"]


def _master(slug: Any, config: Any, store: Any, runtime: Any, now_ms: Any, forced: bool = False) -> Any:
    """Start the front door master under the swarm's master launch lock, so no other starter launches one at once."""
    with master_lock.held(store, slug, STARTER) as refused:
        return [refused] if refused else _launch_master(slug, config, store, runtime, now_ms, forced)


def _launch_master(slug: Any, config: Any, store: Any, runtime: Any, now_ms: Any, forced: bool) -> Any:
    store.redis.hdel(tick.MASTER_WAITING, slug)
    agents = store.agents(slug)
    masters = [a for a in agents if a.lane == tick.MASTER]
    if config.state == "stopping":
        if any(a.lane != tick.MASTER for a in agents):
            return []
        return [tick._retire_master(slug, store, runtime, m, now_ms) for m in masters]
    retired = store.key(slug, "retired-process")
    masters = [m for m in masters if tick.master_seats.is_lead(slug, m) and not store.redis.hexists(retired, m.name)]
    pending = tick.master_start.read(store, slug)
    forced = forced or bool(pending.get("task", {}).get("forced"))
    if any(m.state != "finished" for m in masters) or tick.master_start.blocked(pending, now_ms):
        return []
    if finished_seats.end(store, slug, runtime, masters, now_ms):
        return ["the old master is still running, waiting for it to end before starting the next"]
    held = stand_in.refusal(store, slug, now_ms)
    if refused := held or tick.seat_spawn.placed_elsewhere(runtime, tick.MASTER, {"forced": True} if forced else {}):
        return master_refusals.record(store, slug, tick.MASTER, refused, now_ms)
    if not forced and (refused := tick.seat_spawn.no_slot(config, runtime, tick.MASTER)):
        store.redis.hset(tick.MASTER_WAITING, slug, now_ms)
        return master_refusals.record(store, slug, tick.MASTER, refused, now_ms)

    launched = {}

    def prepare(record: Any) -> Any:
        transfer = tick.transfers.attach(store, slug, record)
        task = (
            {**pending["task"], "transfer": transfer}
            if pending
            else tick.primed(
                store,
                slug,
                record.seat,
                {
                    "id": tick.MASTER,
                    "handoff": store.handoff(slug, tick.MASTER),
                    "peer": store.peer(slug),
                    "transfer": transfer,
                },
            )
        )
        from scripts.swarm import master_launch

        task = master_launch._filled(tick.master_move.pinned(store, slug, task, transfer), config)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType, reportUnknownVariableType]
        task = {**task, "forced": True} if forced else task  # pyright: ignore[reportUnknownVariableType]
        from scripts.swarm import master_tick_launch

        if master_tick_launch.pending(store, slug):
            store.put_agent(
                slug,
                replace(record, profile_decision={"validation": {"deadline_ms": master_tick_launch.LIFETIME_MS}}),
            )
        tick.master_start.begin(store, slug, record.name, task, now_ms)
        tick.affinity.handed_off(store, slug)
        launched.update(task)  # pyright: ignore[reportUnknownMemberType]
        return task  # pyright: ignore[reportUnknownVariableType]

    tick.master_move.supersede(store, slug, runtime.live_names(), now_ms)
    try:
        record, placed = tick.seat_spawn.place(slug, config, store, runtime, tick.MASTER, now_ms, prepare)
    except tick.seat_spawn.SeatFailed as failure:
        return _launch_failed(slug, store, runtime, failure, launched != {}, pending, now_ms)
    tick.affinity.placed(store, slug, placed.harness)
    tick.master_move.placed(store, slug)
    record = tick.placed_record(record, placed)
    reported = runtime.reported(record)
    store.put_agent(slug, replace(record, state="working" if reported else "starting"))
    swarm_priority.master_settled(store, slug, record, seated=True)
    tick.launch_check.begin(store, slug, record, now_ms)
    if reported:
        store.redis.delete(store.key(slug, "master-start"))
        store.clear_handoff(slug, tick.MASTER)
    store.redis.hdel(store.key(slug, "launch-assignments"), tick.MASTER)
    return [f"spawned master {record.name}", *tick.master_move.account_moved(slug, launched, record)]


def _launch_failed(
    slug: str, store: Any, runtime: Any, failure: Any, spawning: bool, pending: dict[str, Any], now_ms: int
) -> list[str]:
    """Settle a failed front door launch: keep the starting record when its spawn call was made and its session may
    live, else drop it."""
    from scripts.swarm import master_launch

    exc, record = failure.error, failure.record
    no_room = tick.seat_spawn.room_refused(exc)
    if (
        spawning
        and not no_room
        and tick.seat_spawn.may_live(store, slug, runtime, record, exc, failure.spawned, failure.after_ms)
    ):
        store.redis.hdel(store.key(slug, "launch-assignments"), tick.MASTER)
        return [master_launch.KEPT.format(name=record.name, error=exc)]
    store.drop_agent(slug, record.name)
    swarm_priority.master_settled(store, slug, record, seated=False)
    if no_room:
        tick.transfers.detach(store, slug, record)
        tick.master_start.withdraw(store, slug, pending)
        return master_refusals.record(store, slug, tick.MASTER, f"the master waits: {exc}", now_ms)
    tick.transfers.failed(store, slug, record)
    tick.affinity.failed(store, slug, str(exc))
    return tick.master_start.failed(store, slug, f"master spawn failed: {exc}", now_ms)


def _retire_master(slug: Any, store: Any, runtime: Any, master: Any, now_ms: Any) -> Any:
    live = master.name in runtime.live_names()
    if held := tick.master_retire.hold(store, slug, master, "the swarm is stopping", live, now_ms):
        return held
    if not tick.retire_watch.retire_unless_gone(
        store, runtime, master, tick.reaper.scratch_homes(slug, master.task), now_ms
    ):
        return f"could not retire {master.name}, retrying next tick"
    store.drop_agent(slug, master.name)
    return f"retired {master.name}"


def respawn_master(slug: Any, store: Any, runtime: Any, now_ms: Any) -> Any:
    from scripts.swarm import controller

    tools = _master_tools(slug, store, runtime)

    def respawn(config: Any, held: Any) -> Any:
        fenced = tools.runtime.fence(held, controller.LOCAL, deadline=_lease_deadline())
        return _respawn_front(slug, config, store, fenced, now_ms, _coordinated_drop(slug, tools))

    return tick._under_tick_lock(slug, store, respawn, "respawn master", tools.coordination)


def _coordinated_drop(slug: str, tools: Any) -> Callable[[str], Any]:
    """Drop a gone master record through the coordination port of a master placement."""
    return lambda name: tools.coordination.store_write("drop_agent", (slug, name), {}, deadline=_lease_deadline())


def _respawn_front(
    slug: Any, config: Any, store: Any, runtime: Any, now_ms: Any, drop: Callable[[str], Any], forced: bool = False
) -> Any:
    """Drop the front door's gone lead masters, then adopt a live one or launch the next. While a stand in holds the
    seat the gone record stays, because its session may still run on the silent home hive."""
    from scripts.swarm import master_fallback, master_start, master_tick_launch

    if refused := stand_in.refusal(store, slug, now_ms):
        return [refused]

    live = runtime.live_names()
    actions: list[str] = []
    for agent in store.agents(slug):
        gone = agent.state not in ("finished", "starting") and agent.name not in live
        if agent.lane == tick.MASTER and gone and tick.master_seats.is_lead(slug, agent):
            beat = master_start.beat_at(store, slug, agent)
            if beat > 0 and now_ms - beat < master_fallback.minutes(os.environ) * 60_000:
                return actions
            drop(agent.name)
            print(f"ended master {agent.name} rule=respawn_front beat_age_ms={now_ms - beat if beat else 'never'}")
            actions.append(f"dropped the gone master {agent.name}")
    launch: Any = partial(master_tick_launch.start, forced=True) if forced else tick._master
    return actions + (
        tick._recover_master(slug, config, store, runtime, now_ms) or launch(slug, config, store, runtime, now_ms)
    )


def revive_master(slug: str, store: RedisStore, runtime: Any, now_ms: int, seat: str) -> list[str]:
    """Respawn master seat ``seat`` for its slave or the operator under the tick lock, through the respawn budget the
    night watch shares."""
    from scripts.swarm import controller
    from scripts.swarm_v2 import slave_seats

    tools = _master_tools(slug, store, runtime)

    def revive(config: Any, held: Any) -> list[str]:
        fenced = tools.runtime.fence(held, controller.LOCAL, deadline=_lease_deadline())
        drop = _coordinated_drop(slug, tools)
        return slave_seats.revive(
            store,
            slug,
            seat,
            now_ms,
            lambda: respawn_seat(slug, store, fenced, seat, now_ms, owned_doc(store, slug), drop),
        )

    return tick._under_tick_lock(slug, store, revive, "revive master", tools.coordination)


def owned_doc(store: RedisStore, slug: str) -> dict[str, Any]:
    """The phases the master seats own as last saved, as a ledger document for a seat fill made outside a tick pass,
    so the fill keeps every phase owner instead of reading an empty ledger as no phases."""
    from scripts.swarm_v2 import masters as master_seats

    seats = master_seats.MasterSeats(store.redis)
    saved = json.loads(store.redis.hget(seats.key(slug), "owners") or "{}")  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return {"phases": [{"id": phase} for phase in saved]}


def respawn_seat(
    slug: str,
    store: RedisStore,
    runtime: Any,
    seat: str,
    now_ms: int,
    doc: dict[str, Any],
    drop: Callable[[str], Any] | None = None,
) -> list[str]:
    """Respawn one master seat inside a held tick lock: the front door by adoption or a forced launch once its gone
    masters are dropped, a numbered seat through the seat fill once its killed master is dropped and nobody holds
    it."""
    from scripts.swarm_v2 import master_fill

    config, drop = store.config(slug), drop or partial(store.drop_agent, slug)
    if seat == tick.MASTER:
        return _respawn_front(slug, config, store, runtime, now_ms, drop, True)
    address = tick.seat_address(slug, seat)
    live, actions = runtime.live_names(), list[str]()
    for agent in store.agents(slug):  # pyright: ignore[reportUnknownMemberType]
        if agent.seat == address and tick.master_start.killed(store, agent, live, now_ms):
            drop(agent.name)
            actions.append(f"dropped the gone master {agent.name}")
    finished_seats.end(store, slug, runtime, [a for a in store.agents(slug) if a.seat == address], now_ms)  # pyright: ignore[reportUnknownMemberType]
    if address in master_fill.taken_seats(store, slug, runtime.live_names()):  # pyright: ignore[reportUnknownMemberType]
        return actions
    payload = master_fill._assignment(store, slug, seat, doc)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    return [*actions, master_fill.launch(slug, config, store, runtime, seat, payload, now_ms)]  # pyright: ignore[reportUnknownMemberType]


def place_master(slug: Any, store: Any, runtime: Any, now_ms: Any) -> Any:
    from scripts.swarm import controller

    tools = _master_tools(slug, store, runtime)

    def place(config: Any, held: Any) -> Any:
        deployment = controller.deployment_for(config, os.environ)
        fenced = tools.runtime.fence(held, deployment, deadline=_lease_deadline())
        return tick._master(slug, config, store, fenced, now_ms)

    return tick._under_tick_lock(slug, store, place, "place master", tools.coordination)


def _under_tick_lock(slug: str, store: RedisStore, act: Any, caller: str, coordination: Coordination) -> Any:
    from scripts.swarm import lease

    if store.config(slug).state in ("stopping", "stopped"):
        return []
    held: Any = coordination.lease(deadline=_lease_deadline())
    if held is None:
        return []
    token = coordination.tick_lock(held, lease.ttl_ms(), caller, deadline=_lease_deadline())
    if token is None:
        return []
    try:
        config = store.ensure_code(slug)  # pyright: ignore[reportUnknownMemberType]
        if config.state in ("stopping", "stopped"):
            return []
        with lease.held_pass(store, slug, held):
            return act(config, held)
    finally:
        coordination.release_tick_lock(token, caller, deadline=_lease_deadline())


def _lease_deadline() -> Deadline:
    """Return the deadline of one lease's life, for the ports a master placement acts through."""
    from scripts.swarm import lease

    return Deadline.after(lease.ttl_ms() / 1000)


def _master_tools(slug: str, store: RedisStore, runtime: Any) -> Tools:
    """Return the port tools a master placement of swarm ``slug`` acts through, as this hive, over ``runtime``."""
    from scripts.swarm.commands import hive_id

    cli: Any = import_module("scripts.swarm.cli")
    return cli._pass_tools(store, slug, hive_id(), None, runtime)


tick: Any = import_module("scripts.swarm.tick")


def _seat_crons(tick: Any, get: Get) -> list[str]:
    """Fire the swarm's due seat crons from its seat cron document, paused or running, none while it stops."""
    from scripts.swarm import seat_crons

    if get("config").state in QUIET_STATES:
        return []
    return seat_crons.fire(get("store"), get("slug"), get("now_ms") / 1000)


registry.register(
    CallStep(
        "seat crons",
        MASTERS,
        _held(_seat_crons),
        needs=RESUMED,
        reads=CONFIG,
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination", "inbox"}),
        feature="seat-crons-swarm-document",
    )
)


def _master_drain_order(tick: Any, get: Get) -> list[str]:
    """Order each master on a draining hive to hand off while another hive can take it, none while the swarm stops."""
    if get("config").state in QUIET_STATES:
        return []
    return tick.master_move.drain_orders(get("slug"), get("config"), get("store"), get("now_ms"))


registry.register(
    CallStep(
        "master drain order",
        MASTERS,
        _held(_master_drain_order),
        needs=RESUMED,
        reads=CONFIG,
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"coordination", "inbox"}),
        feature="master-drain-order",
    )
)


def _stand_in_mail(tick: Any, get: Get) -> list[str]:
    """Move what was stored at the front door seats since the last pass to the pair that stands in for them."""
    moved = stand_in.take_mail(get("store"), get("slug"))
    return [f"items moved to the pair that stands in for the front door: {len(moved)}"] if moved else []


registry.register(
    CallStep(
        "stand in mail",
        MASTERS,
        _held(_stand_in_mail),
        needs=RESUMED,
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"coordination", "inbox"}),
        feature="stand-in-seat-mail",
    )
)
