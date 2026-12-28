from collections import Counter
from typing import Any

from scripts.hive import fold, headroom, placement_waits, registry
from scripts.swarm import ledger_probe, metrics_outbox
from scripts.swarm.store import RedisStore

PATH = dict.fromkeys(("plan", "phase", "slice", "task"), "")
PROBES = metrics_outbox.Table(
    "ledger_probes",
    (
        ("read_s", "Float64"),
        ("write_s", "Float64"),
        ("read_failure", "String"),
        ("write_failure", "String"),
        ("wall_s", "Float64"),
    ),
)
HIVES = metrics_outbox.Table(
    "hive_samples",
    (("hive", "String"), ("name", "String"), ("live", "Int64"), ("heartbeat_age_s", "Float64")),
)


ADMISSION = metrics_outbox.Table("admission_samples", (("outcome", "String"), ("total", "Int64")))
HEADROOM = metrics_outbox.Table(
    "hive_headroom",
    (
        ("hive", "String"),
        ("name", "String"),
        ("scope", "String"),
        ("resource", "String"),
        ("available", "Float64"),
        ("total", "Float64"),
        ("measured_at_ms", "Int64"),
    ),
)
RESOURCE_FIELDS = (
    ("host", "cpu", "cpus", "load5"),
    ("host", "memory", "total_mb", "available_mb"),
    ("pod", "cpu", "pod_cpus", "pod_load"),
    ("pod", "memory", "pod_total_mb", "pod_available_mb"),
)


def admission_rows(store: RedisStore, slug: str, now_ms: int) -> list[dict]:
    totals: Counter[str] = Counter()
    for key in ("pending-admission-total", placement_waits.TOTALS):
        totals.update({outcome: int(total) for outcome, total in store.redis.hgetall(store.key(slug, key)).items()})
    return [
        {
            "event_id": f"admission:{slug}:{now_ms}:{outcome}",
            "ledger": slug,
            "ts_ms": now_ms,
            **PATH,
            "outcome": outcome,
            "total": total,
        }
        for outcome, total in sorted(totals.items())
    ]


def headroom_rows(store: RedisStore, slug: str, now_ms: int) -> list[dict[str, Any]]:
    """The rows of each hive with a fresh reading of its own; the pod limits of its masters member are added to its
    own, the server's figures count once."""
    hives = registry.hives(store.redis)
    inside = fold.owners(store.redis, hives)
    readings = {hive["id"]: headroom.read(store.redis, hive["id"], now_ms) for hive in hives}
    rows: list[dict[str, Any]] = []
    for hive in hives:
        reading = readings[hive["id"]]
        if reading is None or hive["id"] in inside:
            continue
        parts = [held for part, own in inside.items() if own == hive["id"] and (held := readings.get(part))]
        for scope, resource, total_key, value_key in RESOURCE_FIELDS:
            if total_key not in reading or value_key not in reading:
                continue
            added = [part for part in parts if scope == "pod" and total_key in part and value_key in part]
            total = sum(float(each[total_key]) for each in (reading, *added))
            available = sum(float(each[value_key]) for each in (reading, *added))
            if resource == "cpu":
                available = total - available
            rows.append(
                {
                    "event_id": f"headroom:{slug}:{hive['id']}:{now_ms}:{scope}:{resource}",
                    "ledger": slug,
                    "ts_ms": now_ms,
                    **PATH,
                    "hive": hive["id"],
                    "name": hive["name"],
                    "scope": scope,
                    "resource": resource,
                    "available": available,
                    "total": total,
                    "measured_at_ms": reading["measured_at"],
                }
            )
    return rows


def probe_rows(store, slug: str) -> list[dict]:
    samples = ledger_probe.state(store, slug).get("samples")
    if not samples:
        return []
    last = samples[-1]
    return [
        {
            "event_id": f"probe:{slug}:{last['at']}",
            "ledger": slug,
            "ts_ms": last["at"],
            **PATH,
            "read_s": float(last["read_s"]),
            "write_s": float(last["write_s"]),
            "read_failure": last["read_failure"],
            "write_failure": last["write_failure"],
            "wall_s": float(last["wall_s"]),
        }
    ]


def hive_rows(store: RedisStore, slug: str, now_ms: int) -> list[dict[str, Any]]:
    """One row per hive from its own record; its masters member has none."""
    hives = registry.hives(store.redis)
    inside = fold.owners(store.redis, hives)
    return [
        {
            "event_id": f"hive:{slug}:{hive['id']}:{now_ms}",
            "ledger": slug,
            "ts_ms": now_ms,
            **PATH,
            "hive": hive["id"],
            "name": hive["name"],
            "live": int(registry.live(hive, now_ms)),
            "heartbeat_age_s": max(now_ms - hive["heartbeat_at"], 0) / 1000 if hive["heartbeat_at"] > 0 else -1.0,
        }
        for hive in hives
        if hive["id"] not in inside
    ]


def record(box: metrics_outbox.Outbox, store, slug: str, now_ms: int) -> None:
    box.append(PROBES, probe_rows(store, slug))
    box.append(HIVES, hive_rows(store, slug, now_ms))
    box.append(ADMISSION, admission_rows(store, slug, now_ms))
    box.append(HEADROOM, headroom_rows(store, slug, now_ms))
