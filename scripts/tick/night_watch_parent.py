import json
import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any

from redis.exceptions import RedisError

from scripts.swarm import lease, redis_budget, tick_master, timing
from scripts.swarm.health import merge_stall, night_watch, spawn_stall
from scripts.swarm.store import MASTER
from scripts.swarm_v2 import front_door
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline

CAS = "if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end redis.call('SET', KEYS[1], ARGV[2]) return 1"
STALE = "night watch skipped a stale worker decision"


@dataclass(frozen=True)
class Application:
    watch: night_watch.Watch
    authority: tuple[Any, ...]
    reserved: str
    deadline: Deadline


CURRENT: ContextVar[Application | None] = ContextVar("night_watch_application", default=None)


def authority(watch: night_watch.Watch) -> tuple[Any, ...]:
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


def authorized() -> bool:
    current = CURRENT.get()
    if current is None:
        return True
    watch = current.watch
    return (
        not current.deadline.expired
        and authority(watch) == current.authority
        and watch.store.redis.get(watch.store.key(watch.slug, night_watch.KEY)) == current.reserved
    )


def gather(watch: night_watch.Watch, marks: dict[str, Any]) -> dict[str, Any]:
    from scripts.swarm.tick import spawn_holds

    running = watch.store.config(watch.slug).state == "running"
    seat_clear = not running or watch.sleeping or night_watch._seat_held(watch)
    seat_reason = ""
    since = marks.get(night_watch.SEAT, {}).get("since", watch.now_ms)
    if not seat_clear and watch.now_ms - since >= night_watch.SEAT_MS:
        held_by = spawn_holds(watch.store, watch.slug)
        seat_reason = held_by[0] if held_by else tick_master._launch_refusal(watch.store, watch.slug, watch.now_ms)
    waiting, launched, hold = 0, 0, ("", "")
    if running:
        _, ready = night_watch.capacity.ready_work(watch.slug, watch.store, watch.doc)
        waiting = sum(len(tasks) for tasks in ready.values())
        if waiting:
            launched = spawn_stall.launched(watch.store, watch.slug)
            episode = marks.get(night_watch.SPAWN)
            if episode and launched <= episode["launch"] and watch.now_ms - episode["since"] >= night_watch.SPAWN_MS:
                hold = night_watch.held(watch, ready)
    found = []
    if running and not watch.sleeping:
        config = watch.store.config(watch.slug)
        found = timing.call(merge_stall.findings, watch.store, watch.slug, config.repo, watch.now_ms)
    return {
        "slug": watch.slug,
        "now_ms": watch.now_ms,
        "marks": marks,
        "mode": night_watch._mode(watch),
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


def _respawn(watch: night_watch.Watch, reason: str, why: str) -> list[str]:
    if not night_watch._allows(watch, "respawn", reason):
        return [night_watch.LOGGED.format(action=f"respawn the front door master, {reason}")]
    if not authorized():
        return [STALE]
    finished = tick_master.finish_dead_starting(watch.store, watch.slug, watch.runtime, watch.now_ms)
    return finished + (watch.respawn() or [f"front door respawn refused: {why}"])


def _effect(watch: night_watch.Watch, state: dict[str, Any], action: tuple[str, ...]) -> list[str]:
    kind, *args = action
    if kind == "close":
        return night_watch._close(watch, *args)
    if kind == "respawn":
        return _respawn(watch, *args)
    if kind == "alert":
        source, text = args
        return night_watch._alert(watch, state[source], source, text)
    text, summary = args
    if state[night_watch.MERGE].get("raised") != watch.now_ms:
        return []
    env = os.environ if watch.environ is None else watch.environ
    refused = watch.mail(f"Swarm {watch.slug}: dev merges are stuck", text, env, watch.store.config(watch.slug).repo)
    return [f"email to the operator refused: {refused}" if refused else f"emailed the operator: {summary}"]


def apply(
    watch: night_watch.Watch,
    decision: dict[str, Any],
    expected: str | None,
    observed: tuple[Any, ...],
    deadline: Deadline,
) -> list[str]:
    if deadline.expired or authority(watch) != observed:
        return [STALE]
    original = json.loads(expected) if expected else {}
    if decision["generation"] != original.get("generation", 0):
        return [STALE]
    state = decision["state"]
    state["generation"] = decision["generation"] + 1
    reserved = json.dumps(state)
    key = watch.store.key(watch.slug, night_watch.KEY)
    if not watch.store.redis.eval(CAS, 1, key, expected or "", reserved):
        return [STALE]
    token = CURRENT.set(Application(watch, observed, reserved, deadline))
    actions = []
    try:
        for action in decision["actions"]:
            if not authorized():
                actions.append(STALE)
                break
            actions += _effect(watch, state, action)
    finally:
        CURRENT.reset(token)
        watch.store.redis.eval(CAS, 1, key, reserved, json.dumps(state))
    return actions


def run(watch: night_watch.Watch) -> list[str]:
    client = redis_budget.capped(watch.store.redis)
    budget = redis_budget.Budget(client, night_watch.BUDGET_S)
    bound = replace(watch, store=redis_budget.bounded(watch.store, budget))
    deadline = Deadline.after(night_watch.BUDGET_S)
    actions = []
    try:
        expected = bound.store.redis.get(bound.store.key(watch.slug, night_watch.KEY))
        marks = json.loads(expected) if expected else {}
        observed = authority(bound)
        snapshot = gather(bound, marks)
        with timing.step("night watch worker") as record:
            reply = cpu_worker.WORKER.run(cpu_worker.NIGHT_WATCH, snapshot, deadline)
            if record is not None:
                record.update(worker_pid=reply.pid, worker_cpu_s=reply.cpu_s)
        actions = apply(bound, reply.value, expected, observed, deadline)
    except (redis_budget.Spent, RedisError, cpu_worker.WorkerError) as exc:
        budget.why = budget.why or str(exc)
    finally:
        redis_budget.release(client, watch.store.redis)
    if budget.why:
        print(f"night watch skipped the rest of its pass, {budget.why}", file=sys.stderr)
        actions.append(night_watch.SKIPPED.format(why=budget.why))
    return actions
