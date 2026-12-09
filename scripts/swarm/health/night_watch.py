"""Night watch: each tick, with or without a master, holds the front door seat, the spawn path and the dev merge
queue against a limit. Every action passes the night watch gate, deny by default; its findings show in every
mode."""

import json
import os
import sys
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from scripts.gates import modes
from scripts.gates.base import Who
from scripts.gates.enforcement import NIGHT_WATCH
from scripts.hive import placement_waits
from scripts.hive.placement import HAS_ROOM, LOCAL_FULL
from scripts.swarm import capacity, lease, master_start, operator_email, redis_budget, tick_master, timing
from scripts.swarm.health import merge_stall, spawn_stall
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.store import MASTER
from scripts.swarm_v2 import front_door
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline

KEY = "night-watch"
SENDER = "swarm"
SEAT_MS, SPAWN_MS, GAP_MS = 10 * MINUTE_MS, 30 * MINUTE_MS, 5 * MINUTE_MS
RESPAWNS, RESPAWN_WINDOW_MS = 3, 60 * MINUTE_MS
BUDGET_S = 30
SEAT, SPAWN, MERGE = "seat", "spawn", "merge"
SOURCES = (SEAT, SPAWN, MERGE)
HOST, QUOTA, CAP, SLEEP, TICK, UNNAMED = "host room", "quota", "cap", "sleep", "tick", "no named hold"
LIMIT = "agent limit"
SLEEPING = "the master retired with no new tasks, so the tick spawns nothing until a task is added"
SEAT_ALERT = "The front door master seat of swarm {slug} has been empty for {minutes} minutes: {why}"
SPAWN_ALERT = (
    "Swarm {slug} has had {waiting} ready tasks and no agent launch for {minutes} minutes, held by {hold}: {why}"
)
MERGE_ALERT = "Swarm {slug} dev merges are stuck: {summary}. {evidence}"
CLEARED = "The night watch saw it clear: {what}"
GAP = "The night watch starts over after a gap in its passes and raises this again if the fault remains"
LOGGED = "night watch gate not at deny: would {action}"
SKIPPED = "skipped the rest of the night watch pass: {why}"


@dataclass(frozen=True)
class Watch:
    store: Any
    slug: str
    ledger: Any
    runtime: Any
    doc: dict[str, Any]
    now_ms: int
    sleeping: bool
    respawn: Callable[[], list[str]]
    environ: dict[str, str] | None = None
    mail: Callable[..., Any] = operator_email.send


CAS = "if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end redis.call('SET', KEYS[1], ARGV[2]) return 1"
STALE = "night watch skipped a stale worker decision"


@dataclass(frozen=True)
class Application:
    watch: Watch
    authority: tuple[Any, ...]
    reserved: str
    deadline: Deadline


CURRENT: ContextVar[Application | None] = ContextVar("night_watch_application", default=None)
PARENT_DEADLINE: ContextVar[Deadline | None] = ContextVar("night_watch_deadline", default=None)


def authority(watch: Watch) -> tuple[Any, ...]:
    config = watch.store.config(watch.slug)
    seats = tuple(
        sorted(
            (agent.name, agent.generation, agent.seat, agent.state, agent.execution_id)
            for agent in watch.store.agents(watch.slug)
            if agent.lane == MASTER
        )
    )
    occupied = watch.store.seats.occupant(front_door.seat(watch.slug))
    held = lease.current(watch.store, watch.slug)
    owner = (held.owner, held.epoch) if held else None
    return config.state, dict(config.gates), seats, occupied, owner


def authorized(seats: bool = True) -> bool:
    current = CURRENT.get()
    if current is None:
        return True
    watch = current.watch
    observed = authority(watch)
    unchanged = (
        observed == current.authority
        if seats
        else observed[:2] + observed[4:] == current.authority[:2] + current.authority[4:]
    )
    return (
        not current.deadline.expired
        and unchanged
        and watch.store.redis.get(watch.store.key(watch.slug, KEY)) == current.reserved
    )


def gather(watch: Watch, marks: dict[str, Any]) -> dict[str, Any]:
    from scripts.swarm.tick import spawn_holds

    running = watch.store.config(watch.slug).state == "running"
    seat_clear = not running or watch.sleeping or _seat_held(watch)
    seat_reason = ""
    since = marks.get(SEAT, {}).get("since", watch.now_ms)
    if not seat_clear and watch.now_ms - since >= SEAT_MS:
        held_by = spawn_holds(watch.store, watch.slug)
        seat_reason = held_by[0] if held_by else tick_master._launch_refusal(watch.store, watch.slug, watch.now_ms)
    waiting, launched, hold = 0, 0, ("", "")
    if running:
        _, ready = capacity.ready_work(watch.slug, watch.store, watch.doc)
        waiting = sum(len(tasks) for tasks in ready.values())
        if waiting:
            launched = spawn_stall.launched(watch.store, watch.slug)
            episode = marks.get(SPAWN)
            if episode and launched <= episode["launch"] and watch.now_ms - episode["since"] >= SPAWN_MS:
                hold = held(watch, ready)
    found = []
    if running and not watch.sleeping:
        config = watch.store.config(watch.slug)
        found = timing.call(merge_stall.findings, watch.store, watch.slug, config.repo, watch.now_ms)
    return {
        "slug": watch.slug,
        "now_ms": watch.now_ms,
        "marks": marks,
        "mode": _mode(watch),
        "running": running,
        "sleeping": watch.sleeping,
        "seat_clear": seat_clear,
        "seat_reason": seat_reason,
        "waiting": waiting,
        "launch": launched,
        "hold": hold,
        "merge": [
            {"kind": finding.kind, "summary": finding.summary, "evidence": finding.evidence} for finding in found
        ],
    }


def _respawn(watch: Watch, reason: str, why: str) -> list[str]:
    if not _allows(watch, "respawn", reason):
        return [LOGGED.format(action=f"respawn the front door master, {reason}")]
    if not authorized():
        return [STALE]
    return watch.respawn() or [f"front door respawn refused: {why}"]


def _effect(watch: Watch, state: dict[str, Any], action: tuple[str, ...]) -> list[str]:
    kind, *args = action
    if kind == "close":
        return _close(watch, *args)
    if kind == "respawn":
        return _respawn(watch, *args)
    if kind == "alert":
        source, text = args
        return _alert(watch, state[source], source, text)
    text, summary = args
    if state[MERGE].get("raised") != watch.now_ms:
        return []
    env = os.environ if watch.environ is None else watch.environ
    refused = watch.mail(f"Swarm {watch.slug}: dev merges are stuck", text, env, watch.store.config(watch.slug).repo)
    return [f"email to the operator refused: {refused}" if refused else f"emailed the operator: {summary}"]


def apply(
    watch: Watch,
    decision: dict[str, Any],
    expected: str | None,
    observed: tuple[Any, ...],
    deadline: Deadline,
) -> list[str]:
    if deadline.expired or authority(watch) != observed:
        return [STALE]
    original = json.loads(expected) if expected else {}
    if decision["generation"] != original.get("generation", 0) or decision["seats"] != observed[2]:
        return [STALE]
    state = decision["state"]
    state["generation"] = decision["generation"] + 1
    reserved = json.dumps(state)
    key = watch.store.key(watch.slug, KEY)
    if not watch.store.redis.eval(CAS, 1, key, expected or "", reserved):
        return [STALE]
    token = CURRENT.set(Application(watch, observed, reserved, deadline))
    actions, respawned = [], False
    try:
        for action in decision["actions"]:
            if not authorized(seats=not respawned):
                actions.append(STALE)
                break
            emitted = _effect(watch, state, action)
            actions += emitted
            if STALE in emitted:
                break
            respawned = respawned or action[0] == "respawn"
    finally:
        CURRENT.reset(token)
        watch.store.redis.eval(CAS, 1, key, reserved, json.dumps(state))
    return actions


def read(store, slug: str) -> dict:
    raw = store.redis.get(store.key(slug, KEY))
    return json.loads(raw) if raw else {}


def run(watch: Watch) -> list[str]:
    from redis.exceptions import RedisError

    client = redis_budget.capped(watch.store.redis)
    budget = redis_budget.Budget(client, BUDGET_S)
    bound = replace(watch, store=redis_budget.bounded(watch.store, budget))
    parent = PARENT_DEADLINE.get()
    deadline = parent.child(BUDGET_S) if parent is not None else Deadline.after(BUDGET_S)
    actions, marks, expected = [], None, None
    try:
        expected = bound.store.redis.get(bound.store.key(watch.slug, KEY))
        marks = json.loads(expected) if expected else {}
        observed = authority(bound)
        snapshot = gather(bound, marks)
        snapshot["seats"] = observed[2]
        with timing.step("night watch worker") as record:
            reply = cpu_worker.WORKER.run(cpu_worker.NIGHT_WATCH, snapshot, deadline)
            if record is not None:
                record.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
        actions = apply(bound, reply.value, expected, observed, deadline)
    except (redis_budget.Spent, RedisError) as exc:
        budget.why = budget.why or f"Redis failed: {exc}"
        if marks is not None:
            marks.update(at=watch.now_ms, generation=marks.get("generation", 0) + 1)
            try:
                client.eval(CAS, 1, watch.store.key(watch.slug, KEY), expected or "", json.dumps(marks))
            except RedisError as failed:
                budget.why = budget.why or f"Redis failed: {failed}"
    except cpu_worker.WorkerError as exc:
        budget.why = str(exc)
    finally:
        redis_budget.release(client, watch.store.redis)
    if budget.why:
        print(f"night watch skipped the rest of its pass, {budget.why}", file=sys.stderr)
        actions.append(SKIPPED.format(why=budget.why))
    return actions


def _run(watch: Watch, state: dict, actions: list[str]) -> None:
    if watch.now_ms - state.get("at", watch.now_ms) > GAP_MS:
        for source in SOURCES:
            actions += _clear(watch, state, source, GAP)
    state["at"] = watch.now_ms
    for step in (_seat, _spawn, _merge):
        actions += step(watch, state)


def _allows(watch, action, reason):
    return NIGHT_WATCH.allows(watch.store, Who(name=SENDER, swarm=watch.slug), action, reason, watch.now_ms)


def _minutes(watch: Watch, since: int) -> int:
    return (watch.now_ms - since) // MINUTE_MS


def _alert(watch, episode, source, text):
    mode = _mode(watch)
    if mode == "off" or episode.get("raised") or (episode.get("logged") and mode != "enforce"):
        return []
    if not _allows(watch, f"alert {source}", text):
        episode["logged"] = watch.now_ms
        return [LOGGED.format(action=f"raise the {source} alert: {text}")]
    watch.ledger.raise_alert(watch.slug, source, text)
    episode["raised"] = watch.now_ms
    return [f"raised the {source} alert: {text}"]


def _mode(watch):
    return modes.configured(NIGHT_WATCH, watch.store.config(watch.slug).gates)


def _clear(watch, state, source, outcome):
    closed = _close(watch, source, outcome) if state.get(source, {}).get("raised") else []
    state.pop(source, None)
    return closed


def _close(watch, source, outcome):
    closed = []
    for alert in watch.doc.get("alerts") or []:
        if alert.get("source") == source and alert.get("state") != "done":
            watch.ledger.close_alert(watch.slug, alert["id"], outcome)
            closed.append(f"closed the {source} alert: {outcome}")
    return closed


def _seat_held(watch):
    live = watch.runtime.live_names()
    return any(
        a.lane == MASTER and master_start.seated(a, live, watch.doc) and front_door.holds(watch.slug, a.seat)
        for a in watch.store.agents(watch.slug)
    )


def _seat(watch: Watch, state: dict[str, Any]) -> list[str]:
    if watch.store.config(watch.slug).state != "running" or watch.sleeping or _seat_held(watch):
        return _clear(watch, state, SEAT, CLEARED.format(what="the front door master seat is held again"))
    episode = state.setdefault(SEAT, {"since": watch.now_ms})
    minutes = _minutes(watch, episode["since"])
    if watch.now_ms - episode["since"] < SEAT_MS:
        return []
    from scripts.swarm.tick import spawn_holds

    held_by = spawn_holds(watch.store, watch.slug)
    why = held_by[0] if held_by else tick_master._launch_refusal(watch.store, watch.slug, watch.now_ms)
    episode.update(minutes=minutes, why=why)
    actions = []
    due = watch.now_ms - episode.get("respawned", episode["since"]) >= SEAT_MS
    recent = [at for at in state.get("respawns", []) if watch.now_ms - at < RESPAWN_WINDOW_MS]
    if due and len(recent) < RESPAWNS and _mode(watch) != "off":
        reason = f"front door master seat empty {minutes} minutes: {why}"
        episode["respawned"] = watch.now_ms
        state["respawns"] = [*recent, watch.now_ms]
        if _allows(watch, "respawn", reason):
            finished = tick_master.finish_dead_starting(watch.store, watch.slug, watch.runtime, watch.now_ms)
            actions = finished + (watch.respawn() or [f"front door respawn refused: {why}"])
        else:
            actions = [LOGGED.format(action=f"respawn the front door master, {reason}")]
    return actions + _alert(watch, episode, SEAT, SEAT_ALERT.format(slug=watch.slug, minutes=minutes, why=why))


def held(watch, ready) -> tuple[str, str]:
    from scripts.swarm.tick import _host_full, spawn_holds

    if watch.sleeping:
        return SLEEP, SLEEPING
    if host := _host_full(watch.slug, watch.store, watch.now_ms):
        return HOST, host
    decision, config = capacity.read(watch.store, watch.slug), watch.store.config(watch.slug)
    configured = decision.get("configured") or capacity._configured(config)
    agents = [a for a in watch.store.agents(watch.slug) if a.state != "finished"]
    busy = {lane: sum(a.lane == lane for a in agents) for lane in ready}
    waiting = [lane for lane, tasks in ready.items() if tasks]
    if all(busy[lane] >= configured.get(lane, 0) for lane in waiting):
        return CAP, ", ".join(f"{lane} {busy[lane]} of {configured.get(lane, 0)} seats busy" for lane in waiting)
    if decision and not any((decision.get("placements") or {}).get(lane) for lane in waiting):
        return QUOTA, decision.get("reason") or "no lane has a quota placement"
    if held_by := spawn_holds(watch.store, watch.slug):
        return TICK, held_by[0]
    if limit := _agent_limit(watch, ready):
        return LIMIT, limit
    return UNNAMED, decision.get("reason", "no quota decision")


def _agent_limit(watch, ready) -> str:
    since = watch.now_ms - placement_waits.FRESH_MS
    waits = {
        task: row
        for task, row in placement_waits.read(watch.store, watch.slug).items()
        if row["seen_at"] >= since and (f" {HAS_ROOM}" in row["reason"] or LOCAL_FULL in row["reason"])
    }
    covered = {(row["lane"], task) for task, row in waits.items()}
    if any((lane, task["id"]) not in covered for lane, tasks in ready.items() for task in tasks):
        return ""
    local = json.loads(watch.store.redis.get(watch.store.key(watch.slug, spawn_stall.LOCAL_REFUSAL)) or "{}")
    return spawn_stall.refusals(waits, local, since)


def _spawn(watch, state):
    if watch.store.config(watch.slug).state != "running":
        return _clear(watch, state, SPAWN, CLEARED.format(what="the swarm is not running"))
    _, ready = capacity.ready_work(watch.slug, watch.store, watch.doc)
    waiting = sum(len(tasks) for tasks in ready.values())
    if not waiting:
        return _clear(watch, state, SPAWN, CLEARED.format(what="no ready work waits"))
    last, episode = spawn_stall.launched(watch.store, watch.slug), state.get(SPAWN)
    if episode is None or last > episode["launch"]:
        actions = _clear(watch, state, SPAWN, CLEARED.format(what="an agent launched")) if episode else []
        state[SPAWN] = {"since": watch.now_ms, "launch": last}
        return actions
    if watch.now_ms - episode["since"] < SPAWN_MS:
        return []
    hold, why = held(watch, ready)
    if hold == LIMIT:
        return _clear(watch, state, SPAWN, CLEARED.format(what=f"every ready task waits on an agent limit: {why}"))
    minutes = _minutes(watch, episode["since"])
    episode.update(hold=hold, why=why, waiting=waiting, minutes=minutes)
    text = SPAWN_ALERT.format(slug=watch.slug, waiting=waiting, minutes=minutes, hold=hold, why=why)
    return _alert(watch, episode, SPAWN, text)


def _merge(watch, state):
    config = watch.store.config(watch.slug)
    if config.state != "running" or watch.sleeping:
        return _clear(watch, state, MERGE, CLEARED.format(what="the swarm is not running"))
    found = timing.call(merge_stall.findings, watch.store, watch.slug, config.repo, watch.now_ms)
    if not found:
        return _clear(watch, state, MERGE, CLEARED.format(what="no merge finding stands"))
    kinds, episode, actions = sorted(finding.kind for finding in found), state.get(MERGE), []
    if episode is None or not set(kinds) <= set(episode.get("kinds", ())):
        if (episode or {}).get("raised"):
            actions = _close(watch, MERGE, CLEARED.format(what="a new merge finding replaces it"))
        episode = state[MERGE] = {"kinds": kinds}
    summary = "; ".join(finding.summary for finding in found)
    evidence = "; ".join(line for finding in found for line in finding.evidence)
    text = MERGE_ALERT.format(slug=watch.slug, summary=summary, evidence=evidence)
    raised = _alert(watch, episode, MERGE, text)
    if raised and episode.get("raised") == watch.now_ms:
        env = os.environ if watch.environ is None else watch.environ
        refused = watch.mail(f"Swarm {watch.slug}: dev merges are stuck", text, env, config.repo)
        raised.append(f"email to the operator refused: {refused}" if refused else f"emailed the operator: {summary}")
    return actions + raised


def findings(store, slug: str) -> list[Finding]:
    state, found = read(store, slug), []
    if seat := state.get(SEAT, {}).get("why"):
        found.append(
            Finding(
                "empty master seat",
                slug,
                f"The front door master seat has been empty for {state[SEAT]['minutes']} minutes",
                (f"Why it stays empty: {seat}",),
                "ten minutes without a live front door master",
                state[SEAT]["minutes"],
            )
        )
    if hold := state.get(SPAWN, {}).get("hold"):
        episode = state[SPAWN]
        found.append(
            Finding(
                "held spawn",
                slug,
                f"{episode['waiting']} ready tasks and no agent launch for {episode['minutes']} minutes, held by {hold}",
                (f"Hold: {hold}", f"Evidence: {episode['why']}"),
                "thirty minutes of ready work without a launch",
                episode["minutes"],
            )
        )
    return found
