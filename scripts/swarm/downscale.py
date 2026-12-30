from __future__ import annotations

import argparse
import json
import subprocess
import time
from typing import Any, cast

from scripts.hive import lanes
from scripts.swarm import hash_pages, idle, master_retire, operator_grace, preempt, snapshot
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_rank
from scripts.swarm_v2 import slave_seats

REASON = "forced downscale"
WAIT_MS = 25 * 60_000
REFUSED = "downscale requires the operator, a master or the front door's slave"


def command(store: RedisStore, args: argparse.Namespace) -> None:
    from scripts.swarm import cli

    caller = getattr(cli, "_master_or_operator")(store, args, REFUSED, frozenset({MASTER, SLAVE}))
    slave_seats.check_lane_setter(store, caller)
    if args.number < 0:
        raise SwarmError("downscale takes a nonnegative whole number; zero means unlimited")
    store.update(args.slug, max_agents=args.number)
    at = int(time.time() * 1000)
    if args.force and args.number:
        if state(store, args.slug).get("target") != args.number:
            cancel(store, args.slug)
            start(store, args.slug, args.number, at)
        reconcile(store, args.slug, cast(Any, LedgerClient()).state(args.slug), at)
    else:
        cancel(store, args.slug)
    print(json.dumps({"swarm": args.slug, "max_agents": args.number, **report(store, args.slug)}))


def start(store: RedisStore, slug: str, target: int, now_ms: int) -> None:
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
    return frozenset(name for name, row in held.items() if row and row.get("on") and row.get("until", 0) > now_ms)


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
        if agent is None or (row.get("started_at"), row.get("execution_id")) != (agent.started_at, agent.execution_id):
            master_retire.forget(store, slug, name)
            del pending[name]
    keep = sorted(pending, key=lambda name: pending[name]["at"])[: live - cap]
    for name in pending.keys() - set(keep):
        master_retire.forget(store, slug, name, "another departure filled the forced downscale")
    needed = live - cap - len(keep)
    text = f"The swarm is forcing its total down to {cap} agents. " + preempt.HANDOFF.format(slug=slug)
    asked: list[str] = []
    for agent in (a for a in agents if a.name not in pending):
        if len(asked) >= needed or store.config(slug).max_agents != cap:
            break
        if master_retire.ask(store, slug, agent, REASON, text, now_ms):
            asked.append(agent.name)
    return [f"asked {name} to hand off for forced downscale" for name in asked]


def preserve(store: RedisStore, slug: str, agent: AgentRecord) -> dict[str, Any]:
    if agent.lane == "expert":
        return {}
    root = str(cast(Any, snapshot).worktrees(store.config(slug).repo, [agent.name]).get(agent.name, ""))
    if not root:
        return {}
    head = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    branch = subprocess.run(["git", "-C", root, "branch", "--show-current"], capture_output=True, text=True, timeout=30)
    if head.returncode or branch.returncode:
        return {}
    name = branch.stdout.strip()
    pushed = False
    if name and name not in {"main", "master", "v1", "dev"}:
        pushed = (
            subprocess.run(
                ["git", "-C", root, "push", "origin", f"HEAD:refs/heads/{name}"], capture_output=True, timeout=30
            ).returncode
            == 0
        )
    return {"worktree": root, "head": head.stdout.strip(), "pushed": pushed}


def recover(
    store: RedisStore, slug: str, agent: AgentRecord, row: dict[str, Any], kept: dict[str, Any], at: int
) -> None:
    from scripts.handoff import envelope, transfers

    text = (
        "# Handoff v2\n## Intent\nContinue the assigned task after forced downscale.\n"
        f"## Done\n- Observed: runtime kept the worktree and recorded commit {kept.get('head', 'unknown')}.\n"
        "## Stopped at\nThe runtime wrote this recovery handoff after the twenty five minute departure deadline. "
        "Uncommitted work and pending promises are unknown; inspect the retained worktree and task proof.\n"
        "## Decisions and promises\nKeep all retained changes until inspected because the agent did not hand over.\n"
        "## Next\nInspect the retained work and task proof; complete when its state is reconciled.\n"
        f"## Read first\n- ledger:{slug}/tasks/{agent.task} - What work remains assigned?\n"
        "<!-- handoff complete -->"
    )
    previous: dict[str, Any] = cast(Any, store).handoff_envelope(slug, agent.task) or {}
    if previous.get("agent") == agent.name and cast(Any, store).handoff(slug, agent.task):
        return
    built: dict[str, Any] = cast(Any, envelope).build(store, slug, agent, "operator", [row], at)
    built["recovery"] = {"kind": REASON, **kept}
    cast(Any, store).put_handoff(slug, agent.task, text, seat=agent.seat, envelope=built)
    cast(Any, transfers).record(store, slug, agent, "operator", text, at)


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
        if any((a.started_at, a.execution_id) == (agent.started_at, agent.execution_id) for a in current):
            store.redis.hsetnx(store.key(slug, "master-retire-requests"), agent.name, json.dumps(request))


def run(store: RedisStore, slug: str, doc: dict[str, Any], now_ms: int, ledger: Any, runtime: Any) -> list[str]:
    actions = reconcile(store, slug, doc, now_ms)
    rows = {row["id"]: row for row in doc.get("tasks", [])}
    pending = requests(store, slug)
    for agent in store.agents(slug):
        request = pending.get(agent.name)
        if not request or now_ms - request["at"] < WAIT_MS:
            continue
        if operator_grace.keeps(store, slug, agent, True, now_ms):
            continue
        if not report(store, slug)["remaining"]:
            break
        kept = preserve(store, slug, agent)
        if not kept:
            actions.append(f"holding {agent.name}: work preservation is unconfirmed")
            continue
        if not report(store, slug)["remaining"]:
            break
        recover(store, slug, agent, rows.get(agent.task, {}), kept, now_ms)
        actions.extend(retire(store, slug, agent, rows, now_ms, ledger, runtime))
    return actions
