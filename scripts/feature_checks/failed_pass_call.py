"""Live check that a message server silent at the open of the hub's start records reads as a silent store, and that a
pass such a store ends is kept as failed with its step and call, asked of the installed tick over a made up store."""

import json
from contextlib import redirect_stderr
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SLUG = "probe"


def named() -> bool:
    """Whether the kept error of the pass is the silent store's and names the read's step and the line of its open."""
    reconciler: Any = import_module("scripts.hub.reconciler")
    agent_reads: Any = import_module("scripts.swarm.agent_reads")
    outage: Any = import_module("scripts.swarm.outage")
    timing: Any = import_module("scripts.swarm.timing")
    records: Any = import_module("scripts.swarm.store")

    def read(store: Any, slug: str) -> Any:
        return timing.call(reconciler.legacy_agents, store, slug)

    store: Any = SimpleNamespace(key=Mock(return_value=SLUG), agents=Mock(return_value=[]), redis=Mock())
    real = SimpleNamespace(from_environ=Mock(return_value=SimpleNamespace(backend="nats")))
    with (
        patch.object(reconciler, "BusConfig", real),
        patch.object(reconciler, "open_bus", side_effect=TimeoutError("nats: timeout")),
        patch.object(agent_reads, "listed", return_value=[records.AgentRecord(SLUG, "eng", SLUG)]),
        patch.object(outage, "observe"),
        patch.object(timing, "tick_metrics"),
        redirect_stderr(StringIO()),
        timing.tick(SLUG),
        timing.pass_record(store, SLUG),
    ):
        outage.guard_tick(read)(store, SLUG)
    kept: list[dict[str, str]] = [json.loads(call.args[1]) for call in store.redis.lpush.call_args_list]
    return [(entry["error"], entry.get("step"), entry.get("call", "").rpartition(" ")[2]) for entry in kept] == [
        ("StoreSilent: nats did not answer: nats: timeout", "scripts.hub.reconciler.legacy_agents", "hub_started")
    ]
