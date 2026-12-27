import json
import os
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from scripts.hive import parts, registry
from scripts.routing.slots import account_key
from scripts.swarm_v2.runtime.base import LOCAL, RuntimeRouter

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

_PASS_SCAN: list[tuple[object, dict[str, dict[str, Any]]]] = []
_PASS_LOCK = threading.Lock()


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    return RuntimeRouter.from_environ((), os.environ if environ is None else environ).spawn_backend() != LOCAL


def name(slot: str) -> str:
    """The row key of a ``harness:account`` slot, one key for its AH_CC_TOKEN_ slug and its Secret key spelling."""
    harness, account = slot.split(":", 1)
    return f"{harness}:{account_key(account)}"


def _scan(redis: "StoreClient", now: float) -> dict[str, dict[str, Any]]:
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm import agent_lists

    rows: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    hives = [hive for hive in registry.hives(redis) if registry.live(hive, int(now * 1000))]
    names = [f"{registry.key(hive['id'])}:{part}" for hive in hives for part in ("sessions", "quota")]
    reports = cast("list[str | None]", redis.mget(names)) if names else []
    for hive, raw, quota_raw in zip(hives, reports[::2], reports[1::2], strict=True):
        if raw is None:
            continue
        counts = agent_lists.parsed(hive["id"], raw)[0] or {}
        seen.update(execution for ids in counts.get("_executions", {}).values() for execution in ids)
        quotas = json.loads(quota_raw or "{}")
        for slot in hive["slots"]:
            reported = f"{slot['harness']}:{slot['account']}"
            row = rows.setdefault(name(reported), {**slot, "sessions": 0, "quota": None})
            row["sessions"] += counts.get(reported, 0)
            row["masters"] = row.get("masters", 0) + counts.get(f"interactive:{reported}", 0)
            quota = quotas.get(reported)
            if quota is not None and quota["observed_at"] is not None:
                previous = row["quota"]
                if previous is None or quota["observed_at"] > previous["observed_at"]:
                    row.update(slot, quota=quota)
    for slot, count in LaunchSlots(redis).counts(seen).items():
        harness, account = slot.split(":", 1)
        row = rows.setdefault(
            name(slot),
            {"harness": harness, "account": account, "kind": "subscription", "quota": None, "sessions": 0},
        )
        row["sessions"] += count
    return rows


def read(redis: "StoreClient", now: float) -> dict[str, dict[str, Any]]:
    """Every account's row from the live hive reports, scanned once per tick pass and reused by every later read in
    that pass, whichever client asks, since a pass reads the one swarm Redis; outside a pass each call scans."""
    from scripts.tick import pool

    active = pool.active()
    if active is None:
        return _scan(redis, now)
    with _PASS_LOCK:
        if not _PASS_SCAN or _PASS_SCAN[0][0] is not active:
            _PASS_SCAN[:] = [(active, _scan(redis, now))]
        return dict(_PASS_SCAN[0][1])


def sessions(redis: "StoreClient", now: float) -> dict[str, int]:
    """Sessions per account under its Secret key spelling, from live hive reports and unreported launches."""
    counted: dict[str, int] = {}
    rows: Any = read(redis, now)
    for key, row in rows.items():
        account = key.partition(":")[2]
        counted[account] = counted.get(account, 0) + row["sessions"]
    return counted


def current(now: float) -> dict[str, dict]:
    from scripts.swarm.store import shared_client

    redis = shared_client()
    return {} if redis is None else read(redis, now)


def counts(harness: str, now: float) -> dict[str, int]:
    """Sessions per account under its AH_CC_TOKEN_ slug spelling, the name session and quota readers look up."""
    return {
        key.split(":", 1)[1].replace("-", "_"): row["sessions"]
        for key, row in current(now).items()
        if key.startswith(f"{harness}:")
    }


def elsewhere(redis: "StoreClient", harness: str, now: float, own: str) -> dict[str, int]:
    """Per account, what the launch reservation counts beyond this host's own hive report, which is its /proc."""
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm import agent_lists

    slots: dict[str, int] = {}
    seen: set[str] = set()
    for hive in registry.hives(redis):
        if not registry.live(hive, int(now * 1000)):
            continue
        document = f"{registry.key(hive['id'])}:sessions"
        report = agent_lists.processes(redis, hive["id"])[0] or {}
        seen.update(execution for ids in report.get("_executions", {}).values() for execution in ids)
        counted = parts.summed(parts.others(redis, own, document)) if hive["id"] == own else report
        for slot, count in counted.items():
            if slot.startswith(f"{harness}:"):
                slots[slot] = slots.get(slot, 0) + count
    for slot, count in LaunchSlots(redis).counts(seen).items():
        if slot.startswith(f"{harness}:"):
            slots[slot] = slots.get(slot, 0) + count
    held: dict[str, int] = {}
    for slot, count in slots.items():
        account = slot.split(":", 1)[1].replace("-", "_")
        held[account] = held.get(account, 0) + count
    return held


def held_elsewhere(harness: str, now: float, own: str) -> dict[str, int]:
    from scripts.swarm.store import redis_client

    return elsewhere(redis_client(), harness, now, own)
