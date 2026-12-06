"""The master hive unavailable finding: a master waits while the swarm keeps masters on a master hive list."""

from typing import Any

from scripts.hive import placement_waits
from scripts.hive.placement import MASTER
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import RedisStore, SwarmConfig

KIND = "master hive unavailable"


def findings(store: RedisStore, slug: str, config: SwarmConfig, now: int) -> list[Finding]:
    """One finding for the longest master wait while the master hive list is set."""
    if not config.master_hives:
        return []
    rows: dict[str, dict[str, Any]] = placement_waits.read(store, slug)
    waits = [row for row in rows.values() if row["lane"] == MASTER and row["reason"]]
    if not waits:
        return []
    row = min(waits, key=_started)
    return [
        Finding(
            KIND,
            config.master_hives[0],
            f"The master waits for its listed hive {config.master_hives[0]}",
            (f"Master waiting since {row['started_at']}: {row['reason']}",),
            "a master waiting on the master hive list",
            now - _started(row),
        )
    ]


def _started(row: dict[str, Any]) -> int:
    return int(row["started_at"])
