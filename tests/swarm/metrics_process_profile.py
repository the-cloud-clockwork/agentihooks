import cProfile
import io
import json
import pstats
import warnings
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.swarm import metrics, metrics_outbox, metrics_swarm
from scripts.swarm.host_budget import HostSample
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

NOW = 1_800_000_000_000
SLUG = "profile-metrics"


def document() -> dict:
    tasks = [
        {
            "id": f"t{index}",
            "title": f"Stand in task {index}",
            "description": "collection profile " * 100,
            "state": "open" if index < 2175 else "done" if index < 11549 else "claimed",
            "done": 2175 <= index < 11549,
            "lane": "eng",
            "phase": "p",
            "slice": "slices/s",
            "plan_url": "plan",
        }
        for index in range(11588)
    ]
    kinds = ("task claimed", "task done", "task parked", "task unparked", "review round")
    events = [
        {
            "rev": index + 1,
            "kind": kinds[index % len(kinds)],
            "target": f"tasks/t{index % len(tasks)}",
            "at": NOW - (index % 2) * metrics_outbox.DAY_MS - 1000,
            "by": f"worker{index % 100}",
            "reason": "stand in event " * 18,
        }
        for index in range(14405)
    ]
    return {
        "plans": [{"id": "a"}],
        "phases": [{"id": "p", "plan": "plans/a"}],
        "slices": [{"id": "s", "phase": "phases/p"}],
        "tasks": tasks,
        "priorities": [],
        "freezes": [],
        "_meta": {"rev": len(events), "events": events},
    }


def test_profile_existing_collection_at_observed_live_cardinalities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", 0, 0))
    for index in range(100):
        agent = asdict(
            AgentRecord(
                f"worker{index}",
                "eng",
                f"t{index}",
                started_at=NOW - 10000,
                harness="codex",
            )
        )
        store.redis.rpush(store.key(SLUG, "history"), json.dumps({**agent, "ended_at": NOW - 5000, "reason": "done"}))
    for index in range(37):
        store.put_agent(SLUG, AgentRecord(f"live{index}", "eng", f"t{index}", started_at=NOW - 1000))
    transfers = [
        {
            "id": f"handoff{index}",
            "task": f"t{index % 11588}",
            "at": NOW - 2000,
            "predecessor": f"worker{index % 100}",
            "reason": "profile",
        }
        for index in range(10559)
    ]
    monkeypatch.setattr(metrics_swarm.transfers, "since", lambda *args: transfers)
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args: [])
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda *args: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda *args: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm.host_budget, "controller_host", lambda *args: HostSample(1.0, 8, 32000, 0))
    monkeypatch.setattr(metrics.metrics_fleet, "record", lambda *args, **kwargs: None)
    monkeypatch.setattr(metrics.metrics_service, "record", lambda *args: None)
    doc = document()
    swarm = metrics_swarm.TickInput(store, doc, [], lambda url: None, SimpleNamespace(ack_events=lambda *args: None))
    errors: list[str] = []
    box = metrics_outbox.Outbox(tmp_path / "profile.sqlite", metrics_outbox.Settings("http://unused", "", ""))
    profile = cProfile.Profile()
    try:
        profile.enable()
        metrics._ledger(SLUG, NOW, errors, box, swarm)
        metrics._collect(SLUG, NOW, swarm, box, errors, {})
        profile.disable()
        counts = box.db.execute("SELECT tbl, count(*) FROM spool GROUP BY tbl").fetchall()
    finally:
        profile.disable()
        box.close()
    stream = io.StringIO()
    stream.write(f"tasks=11588 events=14405 history=100 live=37 transfers=10559 doc_bytes={len(json.dumps(doc))}\n")
    stream.write(f"rows={counts!r} errors={errors!r}\n")
    for order in ("cumulative", "tottime"):
        pstats.Stats(profile, stream=stream).strip_dirs().sort_stats(order).print_stats(30)
    warnings.warn(stream.getvalue(), stacklevel=1)
    assert errors == []
