"""Swarm status findings keep the health calculator's findings first, then every store detector in its fixed order,
with rows attached, and the parent prunes placement waits, holds outage findings, pauses idle findings while the
ledger is slow and hides judged findings."""

from typing import Any

import pytest

from scripts.swarm import status
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 50_000_000
WORKER = "engineer@a1b2c3-0002"
DETECTORS = (
    "live_binding",
    "retire_watch",
    "stall_watch",
    "drain_watch",
    "launch_check",
    "spawn_stall",
    "harness_pin",
    "step_starvation",
    "night_watch",
    "master_critical",
    "merge_stall",
    "prompt_backlog",
    "urgent_hold",
    "focus_unclaimed",
    "order_waiting",
    "ordering_dependencies",
    "placement_waits",
    "master_hive_findings",
    "standing",
    "early_ends",
    "hive_writes",
    "quiet_hives",
    "slow_links",
    "restore_wait",
    "fresh_wait",
    "lab_build",
)
TASKS = [{"id": "t1", "title": "one", "state": "claimed", "claimed_by": WORKER}]
EVENTS = [{"kind": "claimed", "target": "tasks/t1", "by": WORKER, "at": 1_000}]


@pytest.fixture
def store() -> RedisStore:
    """A swarm with its master and one claimed worker on a fake Redis."""
    from tests.store_double import StoreDouble

    s = RedisStore(StoreDouble())
    s.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0))
    s.put_agent(SLUG, AgentRecord("master@a1b2c3-0001", "master", "", seat="master@sw"))
    s.put_agent(SLUG, AgentRecord(WORKER, "eng", "t1", started_at=1_000))
    return s


def _finding(kind: str, subject: str) -> Finding:
    return Finding(kind, subject, f"{kind} summary", (f"{kind} evidence",), f"{kind} threshold", 1)


def _pinned(monkeypatch: pytest.MonkeyPatch, pruned: list[Any], health: list[Finding]) -> None:
    monkeypatch.setattr(status, "now_ms", lambda: NOW)
    monkeypatch.setattr(status.health, "findings", lambda *a, **k: list(health))
    for name in DETECTORS:
        monkeypatch.setattr(
            f"scripts.swarm.status.{name}.findings",
            lambda *a, _name=name, **k: [_finding(_name.replace("_", " "), "tasks/t1")],
        )
    monkeypatch.setattr(status.placement_waits, "prune", lambda *a: pruned.append(a))


@pytest.mark.feature("swarm-health-findings-order")
def test_status_findings_keep_health_first_then_every_detector_in_its_fixed_order(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    pruned: list[Any] = []
    _pinned(monkeypatch, pruned, [_finding("ceremony", WORKER), _finding("stale claim", "t1")])
    found = status.findings(store, SLUG, store.config(SLUG), TASKS, EVENTS)
    assert [f["kind"] for f in found] == ["ceremony", "stale claim", *(n.replace("_", " ") for n in DETECTORS)]
    assert [f["subject"] for f in found] == [WORKER, "t1", *("tasks/t1" for _ in DETECTORS)]
    assert pruned == [(store, SLUG, TASKS, NOW)]


@pytest.mark.feature("swarm-health-findings-order")
def test_status_findings_attach_rows_to_a_task_finding_before_the_parent_filters(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pinned(monkeypatch, [], [_finding("stale claim", "t1")])
    [stale] = [f for f in status.findings(store, SLUG, store.config(SLUG), TASKS, EVENTS) if f["kind"] == "stale claim"]
    assert (stale["rows_total"], stale["last_outcome"]) == (1, "none recorded")
    assert [(row["kind"], row["target"], row["text"]) for row in stale["rows"]] == [("claimed", "tasks/t1", "one")]


@pytest.mark.feature("swarm-health-findings-order")
def test_status_findings_pause_idle_and_stale_claims_while_the_ledger_is_slow(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pinned(monkeypatch, [], [_finding("idle with claim", WORKER), _finding("stale claim", "t1")])
    monkeypatch.setattr(status.ledger_probe, "holding", lambda *a: True)
    kinds = [f["kind"] for f in status.findings(store, SLUG, store.config(SLUG), TASKS, EVENTS)]
    assert kinds == [n.replace("_", " ") for n in DETECTORS]


@pytest.mark.feature("swarm-health-findings-order")
def test_status_findings_hide_a_judged_finding_inside_its_cooldown(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pinned(monkeypatch, [], [_finding("ceremony", WORKER)])
    [shown, *_] = status.findings(store, SLUG, store.config(SLUG), TASKS, EVENTS)
    status.verdict_store(store, SLUG).judge(shown["id"], "early-real", "watching", "master", NOW)
    kinds = [f["kind"] for f in status.findings(store, SLUG, store.config(SLUG), TASKS, EVENTS)]
    assert kinds == [n.replace("_", " ") for n in DETECTORS]
