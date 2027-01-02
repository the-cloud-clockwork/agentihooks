"""Live check that one status report reads the saved placement answer once and its health findings show that same answer,
over one swarm held in memory."""

import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

SLUG = "probe"
REFUSED = {"task": "urgent", "title": "Ordered repair", "reason": "no machine takes it"}


def once() -> bool:
    """Whether the report and the finding both name the refused task after one read."""
    from scripts.events import state
    from scripts.hive import scope
    from scripts.swarm import fresh_proof, status, swarm_priority
    from scripts.swarm.store import RedisStore, SwarmConfig

    named: list[str] = []

    def findings(store: Any, slug: str, *_: object) -> list[dict[str, Any]]:
        named.extend(found.subject for found in status.ordered_placement_findings(store, slug))
        return []

    with (
        TemporaryDirectory() as home,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}),
        patch.object(state, "backend", return_value="redis"),
        patch.object(scope, "member", return_value=""),
        patch.object(status, "findings", findings),
        patch.object(swarm_priority, "placement_status", wraps=swarm_priority.placement_status) as reads,
    ):
        store: Any = RedisStore(fresh_proof.memory_client())
        store.create(SwarmConfig(SLUG, "/repo", 3, 0))
        swarm_priority.publish(store, SLUG, swarm_priority.PlacementAnswer([], [REFUSED]), status.now_ms())
        runtime: Any = SimpleNamespace(live_names=lambda: set[str]())
        report = status.status_report(store, SLUG, {"tasks": []}, runtime)
    shown = report["ordered_placement"] == {"state": "fresh", "tasks": [REFUSED]}
    return shown and named == ["urgent"] and reads.call_count == 1
