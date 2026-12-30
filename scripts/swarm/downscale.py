from __future__ import annotations

import argparse
import json
import time
from typing import Any, cast

from scripts.hive import lanes
from scripts.swarm import downscale_work, hash_pages, idle, master_retire, operator_grace, preempt
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_rank
from scripts.swarm_v2 import slave_seats

REASON = downscale_work.REASON
WAIT_MS = 25 * 60_000
REFUSED = "downscale requires the operator, a master or the front door's slave"


def command(store: RedisStore, args: argparse.Namespace) -> None:
    from scripts.hub.admission import SwarmTurn
    from scripts.swarm import cli

    caller = getattr(cli, "_master_or_operator")(store, args, REFUSED, frozenset({MASTER, SLAVE}))
    slave_seats.check_lane_setter(store, caller)
    if args.number < 0:
        raise SwarmError("downscale takes a nonnegative whole number; zero means unlimited")
    doc: dict[str, Any] = cast(Any, LedgerClient()).state(args.slug) if args.force and args.number else {}
    with SwarmTurn(store, args.slug) as turn:
        if busy := turn.busy():
            raise SwarmError(busy)
        store.update(args.slug, max_agents=args.number)
        at = int(time.time() * 1000)
        if args.force and args.number:
            if state(store, args.slug).get("target") != args.number:
                start(store, args.slug, args.number, at)
            _reconcile(store, args.slug, doc, at)
        else:
            cancel(store, args.slug)
    print(json.dumps({"swarm": args.slug, "max_agents": args.number, **report(store, args.slug)}))


def start(store: RedisStore, slug: str, target: int, now_ms: int) -> None:
    cancel(store, slug)
    store.redis.set(store.key(slug, "forced-downscale"), json.dumps({"target": target, "at": now_ms}))


def state(store: RedisStore, slug: str) -> dict[str, Any]:
    raw = store.redis.get(store.key(slug, "forced-downscale"))
    return json.loads(raw) if raw else {}


def requests(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    rows = hash_pages.fields(store.redis, store.key(slug, "master-retire-requests"))
    return {name: row for name, raw in rows.items() if (row := json.loads(raw)).get("reason") == REASON}


def cancel(store: RedisStore, slug: str) -> None:
    for name in requests(store, slug):
        master_retire.forget(store, slug, name, "the forced downscale no longer needs this departure")
    store.redis.delete(store.key(slug, "forced-downscale"))


def report(store: RedisStore, slug: str) -> dict[str, Any]:
    force = state(store, slug)
    target = force.get("target", 0)
    live, cap = lanes.swarm_room(store, slug, None)
    active = bool(target and cap == target)
    return {
        "target": target if active else None,
        "remaining": max(0, live - target) if active else 0,
        "asked": list(requests(store, slug)) if active else [],
    }


def status_lines(store: RedisStore, slug: str) -> list[str]:
    forced = report(store, slug)
    if forced["target"] is None:
        return []
    return [f"forced downscale  {forced['remaining']} still to leave  target {forced['target']}"]


def waiting(store: RedisStore, slug: str, agents: list[AgentRecord], now_ms: int) -> frozenset[str]:
    held = idle.waits(store.redis, slug, [a.name for a in agents])
    return frozenset(
        name
        for name, row in held.items()
        if row
        and row.get("on")
        and row.get("until", 0) > now_ms
        and not (
            (idle.heartbeat(store.redis, slug, name) or {}).get("at", 0) > row.get("at", 0)
            and idle.working(store.redis, slug, name, now_ms)
        )
    )


def select(store: RedisStore, slug: str, doc: dict[str, Any], now_ms: int) -> list[AgentRecord]:
    members = lanes.swarm_members(store, slug)
    agents = [a for a in store.agents(slug) if a.name in members and a.lane not in {MASTER, SLAVE}]
    held = waiting(store, slug, agents, now_ms)
    rows = {row["id"]: row for row in doc.get("tasks", [])}
    return sorted(
        agents,
        key=lambda a: (
            a.lane == "expert",
            a.name not in held,
            -ledger_rank.order(rows.get(a.task, {})),
            -a.started_at,
            a.name,
        ),
    )


def reconcile(store: RedisStore, slug: str, doc: dict[str, Any], now_ms: int) -> list[str]:
    from scripts.hub.admission import SwarmTurn

    with SwarmTurn(store, slug) as turn:
        if busy := turn.busy():
            return [busy]
        return _reconcile(store, slug, doc, now_ms)


def current(store: RedisStore, slug: str, agent: AgentRecord, request: dict[str, Any]) -> bool:
    force = state(store, slug)
    live, cap = lanes.swarm_room(store, slug, None)
    if not force or not cap or cap != force["target"] or live <= cap:
        return False
    if request.get("force_at") != force["at"] or master_retire.request(store, slug, agent) != request:
        return False
    return any(
        (a.started_at, a.execution_id, a.generation, a.task)
        == (agent.started_at, agent.execution_id, agent.generation, agent.task)
        for a in store.agents_named(slug, [agent.name])
    )


def refund_due(store: RedisStore, slug: str, agent: AgentRecord) -> bool:
    request = master_retire.request(store, slug, agent)
    if request.get("reason") == REASON and request.get("task") == agent.task:
        return (request.get("started_at"), request.get("execution_id"), request.get("generation")) == (
            agent.started_at,
            agent.execution_id,
            agent.generation,
        )
    built: dict[str, Any] = cast(Any, store).handoff_envelope(slug, agent.task) or {}
    recovery: dict[str, Any] = built.get("recovery", {})
    return recovery.get("kind") == REASON and all(
        recovery.get(key) == value
        for key, value in {
            "started_at": agent.started_at,
            "execution_id": agent.execution_id,
            "generation": agent.generation,
            "claim_generation": store.claim_generation(slug, agent.task),
        }.items()
    )


def _reconcile(store: RedisStore, slug: str, doc: dict[str, Any], now_ms: int) -> list[str]:
    force = state(store, slug)
    if not force:
        return []
    live, cap = lanes.swarm_room(store, slug, None)
    if not cap or cap != force["target"] or live <= cap:
        cancel(store, slug)
        return []
    agents = select(store, slug, doc, now_ms)
    current = {a.name: a for a in agents}
    pending = requests(store, slug)
    for name, row in list(pending.items()):
        agent = current.get(name)
        if (
            agent is None
            or row.get("force_at") != force["at"]
            or (row.get("started_at"), row.get("execution_id"), row.get("generation"), row.get("task"))
            != (agent.started_at, agent.execution_id, agent.generation, agent.task)
        ):
            master_retire.forget(store, slug, name)
            del pending[name]
    keep = sorted(pending, key=lambda name: pending[name]["at"])[: live - cap]
    for name in pending.keys() - set(keep):
        master_retire.forget(store, slug, name, "another departure filled the forced downscale")
    needed = live - cap - len(keep)
    text = f"The swarm is forcing its total down to {cap} agents. " + preempt.HANDOFF.format(slug=slug)
    asked: list[str] = []
    for agent in agents:
        if store.config(slug).max_agents != cap or state(store, slug) != force:
            break
        if agent.name not in keep and (agent.name in pending or needed <= 0):
            continue
        metadata = {
            "force_at": force["at"],
            "generation": agent.generation,
            "task": agent.task,
            "branch": next((r.get("branch", "") for r in doc.get("tasks", []) if r["id"] == agent.task), ""),
        }
        if master_retire.ask(store, slug, agent, REASON, text, now_ms, metadata):
            asked.append(agent.name)
            if agent.name not in keep:
                needed -= 1
    return [f"asked {name} to hand off for forced downscale" for name in asked]


def preserve(store: RedisStore, slug: str, agent: AgentRecord) -> dict[str, Any]:
    host = downscale_work.reports.workspace_host(agent)
    if host:
        return downscale_work.remote(store, slug, agent, host, int(time.time() * 1000))
    return downscale_work.local(store, slug, agent)


def recover(
    store: RedisStore, slug: str, agent: AgentRecord, row: dict[str, Any], kept: dict[str, Any], at: int
) -> None:
    downscale_work.save(store, slug, agent, row, kept, at)


def retire(
    store: RedisStore,
    slug: str,
    agent: AgentRecord,
    rows: dict[str, Any],
    now_ms: int,
    ledger: Any,
    runtime: Any,
) -> list[str]:
    from importlib import import_module

    retire_ended = getattr(import_module("scripts.tick.steps.agents"), "_retire_ended")
    request = master_retire.request(store, slug, agent)
    try:
        return retire_ended(slug, store, ledger, runtime, rows, agent, now_ms)
    finally:
        current = store.agents_named(slug, [agent.name])
        if request and any(
            (a.started_at, a.execution_id, a.generation, a.task)
            == (agent.started_at, agent.execution_id, agent.generation, agent.task)
            for a in current
        ):
            store.redis.hsetnx(store.key(slug, "master-retire-requests"), agent.name, json.dumps(request))


def run(store: RedisStore, slug: str, doc: dict[str, Any], now_ms: int, ledger: Any, runtime: Any) -> list[str]:
    from scripts.hub.admission import SwarmTurn

    actions = reconcile(store, slug, doc, now_ms)
    rows = {row["id"]: row for row in doc.get("tasks", [])}
    pending = requests(store, slug)
    for agent in store.agents(slug):
        request = pending.get(agent.name)
        if not request or now_ms - request["at"] < WAIT_MS:
            continue
        if operator_grace.keeps(store, slug, agent, True, now_ms) or not current(store, slug, agent, request):
            continue
        kept = preserve(store, slug, agent)
        if not kept:
            actions.append(f"holding {agent.name}: work preservation is unconfirmed")
            continue
        with SwarmTurn(store, slug) as turn:
            if turn.busy() or not current(store, slug, agent, request):
                continue
            recover(store, slug, agent, rows.get(agent.task, {}), kept, now_ms)
            if current(store, slug, agent, request):
                actions.extend(retire(store, slug, agent, rows, now_ms, ledger, runtime))
    return actions
