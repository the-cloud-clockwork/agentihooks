"""Live check that the reason an urgent task is held names each full hive and never prints its id, asked of the installed
urgent hold pass over two hives held in memory."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
FULL = "cpu: five minute load 7.00 on 8 CPUs, fits 0 more"
HIVES = (
    {"id": "06db8fa06259f56a", "name": "hive-jr63", "room": 0, "refusal": FULL},
    {"id": "0e6c139894bc3d24", "name": "0e6c139894bc3d24", "room": 0, "refusal": FULL},
)
WANTED = "no hive has admission room: hive-jr63 cpu, unnamed hive cpu"


def named() -> bool:
    """Whether the saved reason reads the named hive by its name and the other one as unnamed, each with its limit."""
    from scripts.hive import auth
    from scripts.swarm import status
    from scripts.swarm.health import urgent_hold
    from scripts.swarm.store import SwarmConfig

    task = {"id": "ready", "title": "ready", "phase": "p", "state": "open", "lane": "eng", "rank": "urgent"}
    phases: list[dict[str, Any]] = [{"id": "p", "title": "p", "depends_on": []}]
    doc: dict[str, Any] = {"overview": "", "tasks": [task], "phases": phases}
    kept: dict[str, str] = {}
    store: Any = MagicMock()
    store.key.return_value = SLUG
    store.config.return_value = SwarmConfig(SLUG, "/gone", 1, 0)
    store.redis.get.side_effect = kept.get
    store.redis.set.side_effect = kept.__setitem__
    health: Any = urgent_hold
    with (
        patch.object(status, "readable_hives", return_value=(list(HIVES), {})),
        patch.object(auth, "member", return_value=None),
    ):
        health.observe(store, SLUG, doc, 0)
    return health.read(store, SLUG)["tasks"]["ready"]["why"] == WANTED
