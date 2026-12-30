import hashlib
import json
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from scripts.hive import hive_names, registry
from scripts.swarm import bottleneck_status, execution_card, lease
from scripts.swarm.store import AUTOMATIC, RedisStore, SwarmConfig
from scripts.swarm_v2.herdr import visibility

TRANSFERS_PUBLISHED = 100
PUBLISHED_KEPT = 4
PUBLISHED: dict[str, tuple[Any, dict[str, Any]]] = {}
PUBLISHED_LOCK = threading.Lock()
PUBLISHED_READ = threading.Lock()
PUBLISHED_WAIT_S = 5.0


def hive_id() -> str:
    from scripts.hive import scope

    return scope.member() or os.environ.get("SWARM_HIVE_ID") or registry.seeded_id() or socket.gethostname()


def bind(store: RedisStore, slug: str, owner: str) -> bool:
    return lease.acquire(store, slug, owner) is not None


def prepare(store: RedisStore, slug: str, command: str, argv: list[str], *, epoch: int | None = None) -> dict:
    store.config(slug)
    held = lease.current(store, slug)
    if epoch is not None and (held is None or held.epoch != epoch):
        raise lease.SwarmError("the controller lease is stale")
    payload = json.dumps([command, argv], separators=(",", ":"))
    return {
        "id": uuid.uuid4().hex,
        "command": command,
        "argv": argv,
        "digest": hashlib.sha256(payload.encode()).hexdigest(),
        "owner": held.owner if held else "",
        "epoch": held.epoch if held else 0,
        "state": "pending",
        "created_at": time.time_ns() // 1_000_000,
    }


def enqueue(pipe, store: RedisStore, slug: str, row: dict) -> None:
    pipe.hset(store.key(slug, "commands"), row["id"], json.dumps(row))
    pipe.rpush(store.key(slug, "command-pending"), row["id"])
    pipe.rpush(store.key(slug, "command-order"), row["id"])


def submit(store: RedisStore, slug: str, command: str, argv: list[str], *, epoch: int | None = None) -> dict:
    row = prepare(store, slug, command, argv, epoch=epoch)
    with store.redis.pipeline() as pipe:
        enqueue(pipe, store, slug, row)
        pipe.execute()
    return row


def rows(store: RedisStore, slug: str) -> list[dict[str, Any]]:
    found = store.redis.hgetall(store.key(slug, "commands"))
    order = store.redis.lrange(store.key(slug, "command-order"), 0, -1)
    return [
        row
        for index, key in enumerate(order)
        if (row := json.loads(found[key]))["state"] in {"pending", "accepted", "failed"} or index >= len(order) - 20
    ]


def claim(store: RedisStore, records: str, key: str, owner: str, epoch: int) -> dict[str, Any] | None:
    """Accept a pending row once, however many processes read the queue; a write to another row only asks again."""
    from scripts.storage.errors import Changed

    client: Any = store.redis
    while True:
        with client.pipeline() as pipe:
            try:
                pipe.watch(records)
                row: dict[str, Any] = json.loads(pipe.hget(records, key))
                if row["state"] != "pending":
                    return None
                row.update(owner=owner, epoch=epoch, state="accepted", accepted_at=time.time_ns() // 1_000_000)
                pipe.multi()
                pipe.hset(records, key, json.dumps(row))
                pipe.execute()
                return row
            except Changed:
                continue


def answer(
    store: RedisStore, slug: str, owner: str, command: str, execute: Callable[[dict[str, Any]], str]
) -> list[str]:
    """Run the pending rows of ``command`` on their own claim, whoever holds the controller lease. Only for a command
    that changes nothing in the swarm."""
    records = store.key(slug, "commands")
    actions: list[str] = []
    for row in rows(store, slug):
        if row["command"] != command or row["state"] != "pending":
            continue
        claimed = claim(store, records, row["id"], owner, row.get("epoch", 0))
        if claimed is None:
            continue
        try:
            error = execute(claimed)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        actions.append(finish(store, slug, claimed, error))
    return actions


def finish(store: RedisStore, slug: str, row: dict[str, Any], error: str) -> str:
    """Record how a claimed row ended, its error with each hive by name for the page, take it off the queue and say
    so."""
    if error:
        error = hive_names.worded(error, hive_names.by_id(store.redis))
    row.update(state="failed" if error else "acknowledged", error=error, acknowledged_at=time.time_ns() // 1_000_000)
    client: Any = store.redis
    with client.pipeline() as pipe:
        pipe.hset(store.key(slug, "commands"), row["id"], json.dumps(row))
        pipe.lrem(store.key(slug, "command-pending"), 1, row["id"])
        pipe.execute()
    return f"control {row['command']} {row['state']}"


def consume(store: RedisStore, slug: str, owner: str, execute: Callable[[dict[str, Any]], str]) -> list[str]:
    held = lease.acquire(store, slug, owner)
    if held is None:
        return []
    pending, records = store.key(slug, "command-pending"), store.key(slug, "commands")
    client: Any = store.redis
    actions: list[str] = []
    for key in client.lrange(pending, 0, -1):
        lease.require(store, slug, held)
        row = json.loads(client.hgetall(records)[key])
        if row["state"] != "pending":
            client.lrem(pending, 1, key)
            continue
        if row["owner"] and row["owner"] != owner:
            continue
        stale = row.get("epoch", 0) not in (0, held.epoch)
        row = claim(store, records, key, owner, held.epoch)
        if row is None:
            continue
        lease.require(store, slug, held)
        error = "the controller lease is stale" if stale else execute(row)
        lease.require(store, slug, held)
        actions.append(finish(store, slug, row, error))
    return actions


def publish(store: RedisStore, slug: str, status: dict[str, Any], tails: dict[str, Any]) -> None:
    shown = {**status, "transfers": status["transfers"][-TRANSFERS_PUBLISHED:]} if "transfers" in status else status
    store.redis.set(store.key(slug, "published"), json.dumps({"status": shown, "workspaces": tails}))


def published_findings(store: RedisStore, slug: str) -> list[dict[str, Any]] | None:
    """Return the health findings of the status swarm ``slug`` last published, or None before its first publish or
    when that status carries none."""
    raw = store.redis.get(store.key(slug, "published"))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return json.loads(raw or "{}").get("status", {}).get("findings")  # pyright: ignore[reportUnknownArgumentType]


LIVE_FIELDS = (
    "scaling",
    "caps_pinned",
    "max_eng",
    "max_ci",
    "max_plan",
    "masters_step",
    "effort_min",
    "effort_max",
    "focus_weight",
    "lane_weights",
    "lane_intents",
    "claude_model",
    "codex_model",
)


def live_config(status: dict[str, Any], config: SwarmConfig) -> dict[str, Any]:
    """The swarm config the page shows: the one the last tick published, with the control state and every Swarm tab
    control it carries read from the stored config as it is now, so a cap, effort or state set since that tick reads
    back at once, and the model a Claude master launches on. Under auto scaling it carries the lane ceilings that tick
    published, bounded by the caps held now, and the lanes that are held."""
    from scripts.swarm import model_pick

    stored = config.__dict__
    published = status.get("config", stored)
    live = {key: stored[key] for key in LIVE_FIELDS if key in published and key in stored} | {
        "state": config.state,
        "autonomy": config.autonomy,
        "master_model": model_pick.master_model(config, "claude"),
    }
    return {**published, **live, **_live_ceilings(status, config)}


def _live_ceilings(status: dict[str, Any], config: SwarmConfig) -> dict[str, Any]:
    from scripts.swarm import plan_cap_floor

    ceilings: dict[str, int] = ((status.get("quota_capacity") or {}).get("autoscale") or {}).get("ceilings") or {}
    if not ceilings or config.scaling not in AUTOMATIC:
        return {}
    return {
        "lane_ceilings": plan_cap_floor.held(config, ceilings, ceilings),
        "held_lanes": [lane for lane in ceilings if plan_cap_floor.lane_held(config, lane)],
    }


def view(store: RedisStore, slug: str) -> dict:
    from scripts.swarm import context_view, lifecycle, quota_refresh, recovery_view, tick_activity

    config = store.config(slug)
    data = json.loads(store.redis.get(store.key(slug, "published")) or "{}")
    status = data.get("status", {"agents": [], "tasks": {}})
    quota = quota_refresh.latest(store, slug, status.get("quota"))
    status = status if quota is None else {**status, "quota": quota}
    now = time.time_ns() // 1_000_000
    terminals = visibility.read(store, slug, now)
    executions, errors = execution_card.cards(status.get("agents", []), terminals)
    return {
        **status,
        "last_tick_activity": tick_activity.read(store, slug),
        "top_bottleneck": bottleneck_status.report(store, slug, now),
        "config": live_config(status, config),
        "commands": rows(store, slug),
        "terminals": terminals,
        "executions": executions,
        "ledger_state_projection_errors": errors,
        "lifecycle": lifecycle.view(store, slug, task_revisions=status.get("task_revisions") or {}),
        "recovery": recovery_view.view(store, slug, now),
        "context": context_view.view(store, slug, now) if context_view.enabled(os.environ) else None,
    }


def part(store: RedisStore, slug: str, name: str) -> dict[str, Any]:
    if name in ("last_tick_activity", "top_bottleneck", "commands", "terminals", "recovery", "context"):
        return {name: live_part(store, slug, name)}
    data = shared_published(store, slug)
    status = data.get("status", {"agents": [], "tasks": {}})
    if name == "config":
        value = live_config(status, store.config(slug))
    elif name in ("quota", "executions", "ledger_state_projection_errors", "lifecycle"):
        value = stored_part(store, slug, name, status)
    elif name in status:
        value = status[name]
    else:
        return {}
    return {name: value}


def shared_published(store: RedisStore, slug: str) -> dict[str, Any]:
    """The published swarm value, parsed once per stored value and shared read only by every part read of it. Reads at
    the same time go one after another, so one fetches the large value and the others find it kept; none waits longer
    than PUBLISHED_WAIT_S for the one before."""
    source: Any = store
    key: str = store.key(slug, "published")
    first = PUBLISHED_READ.acquire(timeout=PUBLISHED_WAIT_S)
    try:
        raw = source.redis.get(key) or "{}"
    finally:
        if first:
            PUBLISHED_READ.release()
    with PUBLISHED_LOCK:
        held = PUBLISHED.pop(key, None)
        if held is None or held[0] != raw:
            held = (raw, json.loads(raw))
        PUBLISHED[key] = held
        while len(PUBLISHED) > PUBLISHED_KEPT:
            del PUBLISHED[next(iter(PUBLISHED))]
    return held[1]


def live_part(store: RedisStore, slug: str, name: str) -> Any:
    from scripts.swarm import context_view, recovery_view, tick_activity

    if name == "last_tick_activity":
        return tick_activity.read(store, slug)
    if name == "top_bottleneck":
        source: Any = bottleneck_status
        return source.report(store, slug, time.time_ns() // 1_000_000)
    if name == "commands":
        return rows(store, slug)
    if name == "recovery":
        recovery_source: Any = recovery_view
        return recovery_source.view(store, slug, time.time_ns() // 1_000_000)
    if name == "context":
        context_source: Any = context_view
        return (
            context_source.view(store, slug, time.time_ns() // 1_000_000) if context_view.enabled(os.environ) else None
        )
    terminal_source: Any = visibility
    return terminal_source.read(store, slug, time.time_ns() // 1_000_000)


def stored_part(store: RedisStore, slug: str, name: str, status: dict[str, Any]) -> Any:
    from scripts.swarm import lifecycle, quota_refresh

    if name == "quota":
        quota_source: Any = quota_refresh
        quota = quota_source.latest(store, slug, status.get("quota"))
        return status.get("quota") if quota is None else quota
    if name == "lifecycle":
        lifecycle_source: Any = lifecycle
        return lifecycle_source.view(store, slug, task_revisions=status.get("task_revisions") or {})
    return execution_part(store, slug, name, status)


def execution_part(store: RedisStore, slug: str, name: str, status: dict[str, Any]) -> Any:
    terminal_source: Any = visibility
    card_source: Any = execution_card
    terminals = terminal_source.read(store, slug, time.time_ns() // 1_000_000)
    executions, errors = card_source.cards(status.get("agents", []), terminals)
    return executions if name == "executions" else errors


def workspaces(store: RedisStore, slug: str) -> dict:
    data = json.loads(store.redis.get(store.key(slug, "published")) or "{}")
    return data.get("workspaces", {})
