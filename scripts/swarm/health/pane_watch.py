from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

from scripts.swarm.health.findings import Finding

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

KEY = "swarm:pane-watch"
STALE_S = 300
UNNAMED = "an unnamed machine"


def fresh(raw: str | None, now: float) -> dict[str, dict[str, Any]]:
    """What each machine's watch wrote at most STALE_S seconds ago, by machine; a broken entry leaves out only its own
    machine. A record in the former shape, which one machine wrote whole, is that of the unnamed machine."""
    try:
        saved: Any = json.loads(raw or "{}")
    except ValueError:
        return {}
    machines: Any = saved.get("machines", {UNNAMED: saved}) if isinstance(saved, dict) else None
    if not isinstance(machines, dict):
        return {}
    found = cast(dict[str, Any], machines)
    return {machine: record for machine, record in found.items() if _is_fresh(record, now)}


def _is_fresh(record: Any, now: float) -> bool:
    try:
        return now - record["at"] <= STALE_S
    except (KeyError, TypeError):
        return False


def _incidents(record: dict[str, Any], slug: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The kind, threshold and row of each incident of this swarm in one machine's record, none when it is broken."""
    try:
        return [
            (item["kind"], item["threshold"], row)
            for item in record["findings"]
            for row in item.get("rows", [])
            if row.get("slug") in ("", slug)
        ]
    except (AttributeError, KeyError, TypeError):
        return []


def findings(redis: StoreClient, slug: str, now_ms: int) -> list[Finding]:
    """One finding for each kind over the watches of all machines, the same in whatever order they wrote."""
    kinds: dict[str, dict[tuple[str, str, str], dict[str, Any]]] = {}
    seen: dict[tuple[str, str, str, str], set[str]] = {}
    limits: dict[str, str] = {}
    for watcher, record in sorted(fresh(redis.get(KEY), now_ms / 1000).items()):
        for kind, threshold, row in _incidents(record, slug):
            limits[kind] = threshold
            machine = row.get("machine", "local")
            named = {**row, "machine": watcher if machine == "local" else machine}
            terminal = row.get("terminal", "")
            place = (row.get("agent", ""), terminal, row.get("pane", "") if terminal else named["machine"])
            seen.setdefault((kind, *place), set()).add(watcher)
            rows = kinds.setdefault(kind, {})
            if place not in rows or row.get("at", 0) >= rows[place].get("at", 0):
                rows[place] = named
    return [_joined(kind, rows, seen, limits[kind]) for kind, rows in sorted(kinds.items())]


def _joined(
    kind: str,
    rows: dict[tuple[str, str, str], dict[str, Any]],
    seen: dict[tuple[str, str, str, str], set[str]],
    threshold: str,
) -> Finding:
    named = sorted(
        (f"{row['machine']}/{row.get('agent', '')} seen by {', '.join(sorted(seen[(kind, *place)]))}", place)
        for place, row in rows.items()
    )
    return Finding(
        kind,
        "operator",
        f"{len(named)} affected panes or machines",
        tuple(text for text, _ in named),
        threshold,
        measure=len(named),
        rows=tuple(rows[place] for _, place in named),
        rows_total=len(named),
        last_outcome="observed",
    )
