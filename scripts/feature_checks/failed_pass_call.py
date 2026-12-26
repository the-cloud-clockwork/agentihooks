"""Live check that a message server silent at the open of the hub's start records reads as a silent store, and that a
pass such a store ends is kept as failed with its step and call, asked of the installed tick over a made up store."""

import json
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SLUG = "probe"


def named() -> bool:
    """Whether the kept error of the pass is the silent store's and names the read's step and the line of its open."""
    from scripts.hub import reconciler
    from scripts.swarm import agent_reads, outage, timing
    from scripts.swarm.store import AgentRecord

    kept: list[dict[str, Any]] = []
    redis = Mock(lpush=Mock(side_effect=lambda key, entry: kept.append(json.loads(entry))))
    store: Any = SimpleNamespace(key=lambda slug, name: f"{slug}:{name}", agents=lambda slug: [], redis=redis)
    real = SimpleNamespace(from_environ=lambda: SimpleNamespace(backend="nats"))
    read = outage.guard_tick(lambda store, slug: timing.call(reconciler.legacy_agents, store, slug))
    with (
        patch.object(reconciler, "BusConfig", real),
        patch.object(reconciler, "open_bus", side_effect=TimeoutError("nats: timeout")),
        patch.object(agent_reads, "listed", return_value=[AgentRecord(SLUG, "eng", SLUG)]),
        patch.object(outage, "observe"),
        patch.object(timing, "tick_metrics"),
        redirect_stderr(StringIO()),
        timing.tick(SLUG),
        timing.pass_record(store, SLUG),
    ):
        read(store, SLUG)
    return [(entry["error"], entry.get("step"), entry.get("call", "").rpartition(" ")[2]) for entry in kept] == [
        ("StoreSilent: nats did not answer: nats: timeout", "scripts.hub.reconciler.legacy_agents", "hub_started")
    ]
