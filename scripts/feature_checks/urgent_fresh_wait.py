"""Live check that an urgent fix waiting for its fresh session check is never reported as claimable but unclaimed, asked
of the installed urgent hold pass over two tasks held in memory."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
WAITING, READY = "waiting", "ready"
LATER_MS = 660_000


def _row(task_id: str, **fields: str) -> dict[str, Any]:
    return {"id": task_id, "title": task_id, "phase": "p", "state": "open", "lane": "eng", "rank": "urgent", **fields}


def named() -> bool:
    """Whether eleven minutes report the claimable urgent task alone and the other one carries its wait as the reason."""
    from scripts.swarm import fresh_proof
    from scripts.swarm.health import urgent_hold
    from scripts.swarm.store import SwarmConfig

    waiting = _row(WAITING, awaiting=fresh_proof.FRESH, fresh_check="fresh-receipt-rule")
    phases: list[dict[str, Any]] = [{"id": "p", "title": "p", "depends_on": []}]
    doc: dict[str, Any] = {"overview": "", "tasks": [waiting, _row(READY)], "phases": phases}
    kept: dict[str, str] = {}
    store: Any = MagicMock()
    store.key.return_value = SLUG
    store.config.return_value = SwarmConfig(SLUG, "/gone", 1, 0)
    store.redis.get.side_effect = kept.get
    store.redis.set.side_effect = kept.__setitem__
    health: Any = urgent_hold
    with patch.object(health, "hives_full", return_value=""):
        health.observe(store, SLUG, doc, 0)
        held: dict[str, Any] = health.observe(store, SLUG, doc, LATER_MS)
    reported = [finding.id for finding in health.findings(store, SLUG)]
    return reported == [f"urgent-unclaimable/{READY}"] and held[WAITING]["why"] == fresh_proof.reason(waiting)
