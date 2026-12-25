import json
from typing import TYPE_CHECKING, Any, cast

from scripts.hive.placement import HAS_ROOM, HIVE, MASTER, NEEDS_WORKSTATION, NO_UI_HIVE
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import RedisStore

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient, StorePipeline

WAIT_MS = 30 * 60_000
FRESH_MS = 5 * 60_000
WAITS = "hive-placement-waits"
TOTALS = "admission-outcome-total"
ADMITTED = "admitted"


def admitted(store: RedisStore, slug: str, count: int = 1) -> None:
    """Count launches a hive admitted for this swarm; a negative count takes back a launch that failed."""
    cast("StoreClient", store.redis).hincrby(store.key(slug, TOTALS), ADMITTED, count)  # pragma: no mutate


def _category(reason: str) -> str:
    """The admission refusal category a new or changed wait counts under."""
    from scripts.hive import admission

    return admission.category(reason)


def read(store: RedisStore, slug: str) -> dict[str, dict[str, Any]]:
    return {task: json.loads(raw) for task, raw in store.redis.hgetall(store.key(slug, WAITS)).items()}


def observe(store: RedisStore, slug: str, lane: str, task: str, reason: str, now: int, workstation: str = "") -> None:
    from scripts.storage.errors import Changed

    key = store.key(slug, WAITS)
    with store.redis.pipeline() as pipe:
        while True:
            try:
                pipe.watch(key)
                raw = pipe.hget(key, task)
                previous: dict[str, Any] = json.loads(raw) if raw else {}
                started = now
                same = previous.get("reason") == reason and previous.get("lane") == lane
                if reason and same:
                    started = previous["started_at"]
                pipe.multi()
                if reason and not same:
                    cast("StorePipeline", pipe).hincrby(store.key(slug, TOTALS), _category(reason))  # pragma: no mutate
                if reason:
                    row = {"lane": lane, "reason": reason, "started_at": started, "seen_at": now}
                    if workstation:
                        row["workstation"] = workstation
                    pipe.hset(key, task, json.dumps(row))
                else:
                    pipe.hdel(key, task)
                pipe.execute()
                return
            except Changed:
                continue


def prune(store: RedisStore, slug: str, tasks: list[dict[str, Any]], now: int) -> None:
    """Drop the waits of tasks no longer active; a master seat's wait stays while the tick still sees it refused."""
    active = {task["id"] for task in tasks if task.get("state") not in ("done", "cancelled")}
    for task, row in read(store, slug).items():
        if task not in active and not (row["lane"] == MASTER and now - row["seen_at"] < FRESH_MS):
            store.redis.hdel(store.key(slug, WAITS), task)


def workstation_waiting(store: RedisStore, machine: str, now: int) -> int:
    return sum(
        1
        for slug in store.slugs()
        for row in read(store, slug).values()
        if row.get("workstation") == machine
        and now - row["seen_at"] < FRESH_MS
        and (
            (row["reason"].startswith(f"no {HIVE} ") and f" {HAS_ROOM}" in row["reason"])
            or row["reason"] == NEEDS_WORKSTATION
        )
    )


def findings(store: RedisStore, slug: str, now: int) -> list[Finding]:
    missing = {}
    for task, row in read(store, slug).items():
        reason = row["reason"]
        if reason == NO_UI_HIVE:
            wanted = "ui"
        elif reason.startswith("no live hive takes "):
            wanted = reason.removeprefix("no live hive takes ")
        else:
            continue
        age = now - row["started_at"]
        if age < WAIT_MS:
            continue
        found = Finding(
            "missing hive",
            wanted,
            f"Wanted {wanted} hive has been missing for thirty minutes",
            (f"Task {task} waiting since {row['started_at']}: {reason}",),
            "thirty minutes",
            age,
        )
        if wanted not in missing or age > missing[wanted].measure:
            missing[wanted] = found
    return [missing[wanted] for wanted in sorted(missing)]
