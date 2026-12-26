"""The master hive unavailable finding: a master waits while the swarm keeps masters on a master hive list."""

from typing import Any

from scripts.hive import placement_waits
from scripts.hive.placement import MASTER
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import RedisStore, SwarmConfig

KIND = "master hive unavailable"


def findings(store: RedisStore, slug: str, config: SwarmConfig, now: int) -> list[Finding]:
    """One finding for the longest master wait while the master hive list is set. A front door held for a stand in
    waits for nothing, so its row, also one from before the stand in, raises none."""
    from scripts.swarm_v2 import stand_in

    if not config.master_hives:
        return []
    waits = [
        (row, seat == MASTER)
        for seat, row in placement_waits.read(store, slug).items()
        if row["lane"] == MASTER and row["reason"]
    ]
    if waits and stand_in.refusal(store, slug, now):
        waits = [(row, front) for row, front in waits if not front]
    if not waits:
        return []
    row, front = min(waits, key=lambda wait: _started(wait[0]))
    hive = _blocking(store, slug, config.master_hives, now, front)
    return [
        Finding(
            KIND,
            hive,
            f"The master waits for its listed hive {hive}",
            (f"Master waiting since {row['started_at']}: {row['reason']}",),
            "a master waiting on the master hive list",
            now - _started(row),
        )
    ]


def _blocking(store: RedisStore, slug: str, listed: list[str], now: int, front: bool) -> str:
    """The listed hive the master's seat waits on while one is live, else every listed hive; the home hive of a front
    door another master stands in for."""
    from scripts.hive import placement
    from scripts.hive.launch import loaded_hives
    from scripts.swarm_v2 import stand_in

    home = stand_in.front_home(store.redis, slug) if front else None
    chosen = placement.master_hosts(loaded_hives(store), listed, now, front, home)
    blocking = [home.hive] if home else listed
    return ", ".join(blocking) if isinstance(chosen, placement.Wait) else chosen[0]["id"]


def _started(row: dict[str, Any]) -> int:
    return int(row["started_at"])
