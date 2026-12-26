"""The fleet dashboard sample, read each tick from the sources this tick can reach, exported as panel series."""

import json
import time
from collections.abc import Callable
from pathlib import Path

from hooks.connectors import brain
from hooks.context import project_cache
from scripts.events import state
from scripts.events.bus import StateConflict
from scripts.swarm import metrics_outbox
from scripts.swarm.store import RedisStore
from scripts.swarm_v2 import fleet_dashboard, quota
from scripts.swarm_v2.api.health import Health

PANELS = metrics_outbox.Table(
    "fleet_panels",
    (("panel", "String"), ("series", "String"), ("subject", "String"), ("value", "Float64")),
)
SOURCES = metrics_outbox.Table("fleet_sources", (("source", "String"), ("available", "Int64"), ("readings", "Int64")))
UNREAD = ("brain_denials",)
CHECKPOINTS = "fleet-checkpoint"
CHECKPOINT_TTL_MS = 7 * 24 * 3600 * 1000
KUBERNETES = "kubernetes"
VIEWER = fleet_dashboard.Viewer("metrics", frozenset())


def feed_path() -> Path:
    return project_cache.feed_file()


def feed_at_ms() -> int:
    read = [path.stat().st_mtime for path in (feed_path(), brain.feed_file()) if path.exists()]
    return int(max(read, default=0) * 1000)


def _pool(name: str) -> dict:
    return {"pool": name} if name else {}


def _attempts(store: RedisStore, slug: str, pool: str) -> tuple[list, list]:
    beats = {key: json.loads(raw) for key, raw in store.redis.hgetall(store.key(slug, "heartbeats")).items()}
    active = [
        {
            "execution_id": agent.execution_id,
            "seat": seat,
            "task": agent.task,
            "phase": fleet_dashboard.ACTIVE,
            "terminal": "attached" if agent.pane_id else "detached",
            "authority": beats[agent.execution_id]["state"] if agent.execution_id in beats else "local",
            **_pool(pool if agent.runtime_backend == KUBERNETES else ""),
        }
        for seat, agent in sorted(store.execution_occupants(slug).items())
    ]
    pending = [
        {
            "execution_id": "",
            "seat": "",
            "task": task,
            "phase": fleet_dashboard.PENDING,
            "requested": json.loads(raw)["resources"],
            "terminal": "detached",
            "authority": "pending",
            **_pool(pool),
        }
        for task, raw in sorted(store.redis.hgetall(store.key(slug, "pending-admission")).items())
    ]
    return active, pending


def _quota(store: RedisStore, now_ms: int) -> list[dict]:
    found = []
    for harness in sorted(quota.HARNESSES):
        for account in sorted(quota.latest_all(store.redis, harness)):
            until = int(store.redis.get(quota.wait_key(account, harness)) or now_ms)
            waiting = until > now_ms
            found.append(
                {
                    "account": account,
                    "state": "waiting" if waiting else "allowed",
                    "since_ms": until - quota.WAIT_MS if waiting else now_ms,
                    "resets_at_ms": until,
                }
            )
    return found


def _checkpoint_rows(store, slug, active, found=None):
    saved = state.for_store(store, CHECKPOINTS)
    for _ in range(16):
        now_ms = int(time.time() * 1000)
        entry = saved.get(slug)
        rows = json.loads(entry.value) if entry is not None else {}
        rows = {key: row for key, row in rows.items() if row["expires_at_ms"] > now_ms}
        for execution_id in active:
            if execution_id in rows:
                rows[execution_id]["expires_at_ms"] = now_ms + CHECKPOINT_TTL_MS
        if found is not None:
            rows[found["execution_id"]] = {"checkpoint": found, "expires_at_ms": now_ms + CHECKPOINT_TTL_MS}
        value = json.dumps(rows).encode()
        try:
            if entry is None:
                saved.create(slug, value)
            else:
                saved.update(slug, value, entry.revision)
        except StateConflict:
            continue
        return {key: row["checkpoint"] for key, row in rows.items()}
    raise StateConflict("metrics checkpoints remained busy")


def record_checkpoint(store: RedisStore, slug: str, execution_id: str, seat: str, taken_at_ms: int) -> None:
    found = {"execution_id": execution_id, "seat": seat, "taken_at_ms": taken_at_ms}
    _checkpoint_rows(store, slug, (), found)


def _checkpoints(store: RedisStore, slug: str) -> list[dict]:
    agents = sorted(store.execution_occupants(slug).items())
    taken = _checkpoint_rows(store, slug, [agent.execution_id for _, agent in agents])
    return [
        taken.get(
            agent.execution_id,
            {"execution_id": agent.execution_id, "seat": seat, "taken_at_ms": agent.started_at},
        )
        for seat, agent in agents
    ]


def sample(store: RedisStore, slug: str, now_ms: int, feed_at: int, pools: list[dict] | None = None) -> dict:
    active, pending = _attempts(store, slug, pools[0]["pool"] if pools else "")
    archive = Health(store, slug, clock=lambda: now_ms / 1000).diagnose()["pipeline"]["archive"]
    return {
        "seq": now_ms,
        "at_ms": now_ms,
        "pools": pools or [],
        "attempts": active + pending,
        "quota": _quota(store, now_ms),
        "archive": archive,
        "checkpoints": _checkpoints(store, slug),
        "brain": {"feed_at_ms": feed_at, "denials": []},
    }


def _values(panels: dict) -> list[tuple[str, str, str, float]]:
    found = []
    for panel, series in panels.items():
        if isinstance(series, list):
            found += [
                (panel, key, row["pool"], float(item["value"])) for row in series for key, item in row["series"].items()
            ]
            continue
        for key, item in series.items():
            value = item["value"] if isinstance(item, dict) else item
            if isinstance(value, dict):
                found += [(panel, key, subject, float(count)) for subject, count in value.items()]
            elif isinstance(value, bool | int | float):
                found.append((panel, key, "", float(value)))
    return found


def panel_rows(slug: str, now_ms: int, panels: dict, fresh_feed: bool) -> list[dict]:
    return [
        {
            "event_id": f"fleet:{slug}:{now_ms}:{panel}:{series}:{subject}",
            "ledger": slug,
            "ts_ms": now_ms,
            **dict.fromkeys(("plan", "phase", "slice", "task"), ""),
            "panel": panel,
            "series": series,
            "subject": subject,
            "value": value,
        }
        for panel, series, subject, value in _values(panels)
        if series != "cross_scope_denials" and (fresh_feed or panel != "knowledge")
    ]


def source_rows(slug: str, now_ms: int, found: dict, pools_read: bool = False) -> list[dict]:
    active = [row for row in found["attempts"] if row["phase"] == fleet_dashboard.ACTIVE]
    counts = {
        "executions": (1, len(active)),
        "pending_admissions": (1, len(found["attempts"]) - len(active)),
        "quota": (1, len(found["quota"])),
        "archive": (1, len(found["archive"])),
        "brain_feed": (1, 1) if found["brain"]["feed_at_ms"] else (0, 0),
        "pools": (1, len(found["pools"])) if pools_read else (0, 0),
        "checkpoints": (1, len(found["checkpoints"])),
        **dict.fromkeys(UNREAD, (0, 0)),
    }
    return [
        {
            "event_id": f"fleet-source:{slug}:{now_ms}:{source}",
            "ledger": slug,
            "ts_ms": now_ms,
            **dict.fromkeys(("plan", "phase", "slice", "task"), ""),
            "source": source,
            "available": available,
            "readings": readings,
        }
        for source, (available, readings) in counts.items()
    ]


def record(
    box: metrics_outbox.Outbox,
    store: RedisStore,
    slug: str,
    now_ms: int,
    feed: Callable[[], int] = feed_at_ms,
    pools: Callable[[], list[dict] | None] | None = None,
) -> dict:
    read = pools() if pools is not None else None
    found = sample(store, slug, now_ms, feed(), read)
    panels = fleet_dashboard.dashboard(found, VIEWER, fleet_dashboard.definition())["panels"]
    box.append(PANELS, panel_rows(slug, now_ms, panels, bool(found["brain"]["feed_at_ms"])))
    box.append(SOURCES, source_rows(slug, now_ms, found, read is not None))
    return found
