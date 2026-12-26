import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import status, timing
from scripts.swarm.health import compute as health_compute
from scripts.swarm.health.findings import Finding, Limits
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import cpu_worker
from scripts.tick.adapters.calls import SpawnStoreCalls
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline
from scripts.tick.ports import UndeclaredEffect
from scripts.tick.steps import report

pytestmark = pytest.mark.unit
FEATURE = "tick-health-findings-worker"
JOB = "scripts.swarm.health.compute.compute"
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


def _snapshot() -> health_compute.Snapshot:
    return health_compute.Snapshot(
        {"tasks": [], "_meta": {"events": []}, "review_rounds": {}},
        [],
        {},
        Limits(),
        frozenset(),
        frozenset(),
        {},
        [],
    )


def _pass() -> tuple[dict[str, Any], list[str], list[float], dict[str, Any]]:
    calls: list[str] = []
    clock = [0.0]
    record: dict[str, Any] = {"pass_id": "health pass"}
    state: dict[str, Any] = {
        "slug": "sw",
        "config": SimpleNamespace(),
        "store": object(),
        "view": object(),
        "doc": {},
        "box": {},
        "deadline": Deadline(10, lambda: clock[0]),
    }
    gathered = SimpleNamespace(snapshot=_snapshot())

    def run(request: dict[str, Any], *, deadline: Deadline) -> Any:
        assert deadline is state["deadline"]
        assert isinstance(request["store"], SpawnStoreCalls)
        calls.append(request["job"])
        if request["job"] == "health gather":
            assert request["tasks"] == request["events"] == []
            assert request["view"] is state["view"]
            return gathered
        assert request["job"] == "health apply"
        assert request["gathered"] is gathered
        assert request["found"] == ["child finding"]
        return ["visible finding"]

    state["tools"] = SimpleNamespace(host=SimpleNamespace(run=run), coordination=object(), inbox=object())
    return state, calls, clock, record


@pytest.mark.feature("tick-health-findings-worker")
def test_current_health_worker_reply_is_filtered_in_parent_then_published(monkeypatch: pytest.MonkeyPatch) -> None:
    state, calls, _, record = _pass()

    def run(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        calls.append("worker")
        assert name == JOB
        assert payload == _snapshot()
        assert deadline is state["deadline"]
        return cpu_worker.Reply(["child finding"], 123, 0.02)

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    token = timing.PASS.set(record)
    try:
        assert report._health_findings(SimpleNamespace(), state.get) is None
    finally:
        timing.PASS.reset(token)
    assert calls == ["health gather", "worker", "health apply"]
    assert state["box"] == {"health attempted": True, "found": ["visible finding"]}


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("stage", ["health gather", "worker", "health apply"])
@pytest.mark.parametrize("stale", ["deadline", "view", "doc", "box", "pass ended"])
def test_expired_or_stale_health_pass_never_publishes(monkeypatch: pytest.MonkeyPatch, stage: str, stale: str) -> None:
    state, calls, clock, record = _pass()
    parent = state["tools"].host.run

    def invalidate() -> None:
        if stale == "deadline":
            clock[0] = 10.0
        elif stale == "view":
            state["view"] = object()
        elif stale == "doc":
            state["doc"] = {}
        elif stale == "box":
            state["box"] = {}
        else:
            record["end_ms"] = 1

    def host(request: dict[str, Any], *, deadline: Deadline) -> Any:
        value = parent(request, deadline=deadline)
        if request["job"] == stage:
            invalidate()
        return value

    def worker(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        calls.append("worker")
        if stage == "worker":
            invalidate()
        return cpu_worker.Reply(["child finding"], 123, 0.02)

    state["tools"].host.run = host
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    token = timing.PASS.set(record)
    try:
        assert report._health_findings(SimpleNamespace(), state.get) is None
    finally:
        timing.PASS.reset(token)
    assert "found" not in state["box"]
    expected = ["health gather", "worker", "health apply"]
    assert calls == expected[: expected.index(stage) + 1]


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize(
    "error", [cpu_worker.Expired, cpu_worker.WorkerTimeout, cpu_worker.Oversize, cpu_worker.WorkerError]
)
def test_failed_health_worker_reply_runs_no_parent_apply_or_publication(
    monkeypatch: pytest.MonkeyPatch, error: type[cpu_worker.WorkerError]
) -> None:
    state, calls, _, _ = _pass()

    def run(*args: Any) -> Any:
        calls.append("worker")
        raise error("health job failed")

    monkeypatch.setattr(cpu_worker.WORKER, "run", run)
    with pytest.raises(error, match="health job failed"):
        report._health_findings(SimpleNamespace(), state.get)
    assert calls == ["health gather", "worker"]
    assert "found" not in state["box"]


@pytest.mark.feature("tick-health-findings-worker")
def test_shared_health_worker_preserves_all_detector_findings_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0)
    store.create(config)
    for detector in DETECTORS:
        monkeypatch.setattr(
            getattr(status, detector),
            "findings",
            lambda *args, _name=detector, **kwargs: [Finding(_name, "subject", _name, (_name,), "threshold", 1)],
        )
    tasks = [{"id": "sample", "state": "open", "description": "unused long details"}]
    view = object()
    monkeypatch.setattr(status.checks, "from_view", lambda *args, **kwargs: (set(), set()))
    monkeypatch.setattr(status.checks, "cached", lambda *args, **kwargs: pytest.fail("cached view was lost"))
    expected = status.findings(store, "sw", config, tasks, [], view=view)
    gathered = status.gather_findings(store, "sw", config, tasks, [], view=view)
    assert gathered.snapshot.ledger["tasks"] == [{"id": "sample", "state": "open", "pr_url": False}]
    deadline = Deadline.after(30)
    tools = SimpleNamespace(
        host=local_host(store, "sw", {}),
        coordination=StoreCoordination(store, "sw", "health"),
        inbox=object(),
    )
    state = {
        "slug": "sw",
        "config": config,
        "doc": {"tasks": tasks},
        "view": view,
        "box": {},
        "tools": tools,
        "deadline": deadline,
    }
    worker = cpu_worker.Worker()
    monkeypatch.setattr(cpu_worker, "WORKER", worker)
    try:
        report._health_findings(SimpleNamespace(), state.get)
        assert state["box"]["found"] == expected
        assert [row["kind"] for row in expected] == list(DETECTORS)
        assert worker._child is not None and worker._child.pid != os.getpid()
    finally:
        worker.close()


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("effects", [frozenset({"host"}), frozenset({"coordination"})])
def test_parent_health_reads_and_pruning_require_declared_ports(
    monkeypatch: pytest.MonkeyPatch, effects: frozenset[str]
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0)
    store.create(config)

    def prune(proxy: Any, *args: Any) -> None:
        proxy.redis.set("health-pruned", "yes")

    monkeypatch.setattr(status.placement_waits, "prune", prune)
    monkeypatch.setattr(cpu_worker.WORKER, "run", lambda *args: pytest.fail("worker ran before parent authority"))
    tools = replace(
        fake_tools(), host=local_host(store, "sw", {}), coordination=StoreCoordination(store, "sw", "health")
    ).for_effects(effects)
    state = {
        "slug": "sw",
        "config": config,
        "doc": {},
        "view": None,
        "box": {},
        "tools": tools,
        "deadline": Deadline.after(10),
    }
    with pytest.raises(UndeclaredEffect):
        report._health_findings(SimpleNamespace(), state.get)
    assert "found" not in state["box"]
    assert not store.redis.exists("health-pruned")


@pytest.mark.feature("tick-health-findings-worker")
def test_health_worker_records_child_cpu_and_process(monkeypatch: pytest.MonkeyPatch) -> None:
    state, _, _, _ = _pass()
    measured: dict[str, Any] = {}

    @contextmanager
    def step(name: str) -> Iterator[dict[str, Any]]:
        assert name == "health worker"
        yield measured

    monkeypatch.setattr(timing, "step", step)
    monkeypatch.setattr(cpu_worker.WORKER, "run", lambda *args: cpu_worker.Reply(["child finding"], 123, 0.02))
    report._health_findings(SimpleNamespace(), state.get)
    assert measured == {"worker_pid": 123, "worker_cpu_s": 0.02}


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("ended", [False, True])
def test_health_pass_already_expired_or_ended_never_gathers(monkeypatch: pytest.MonkeyPatch, ended: bool) -> None:
    state, calls, clock, record = _pass()
    if ended:
        record["end_ms"] = 1
    else:
        clock[0] = 10
    monkeypatch.setattr(cpu_worker.WORKER, "run", lambda *args: pytest.fail("worker ran for a closed pass"))
    token = timing.PASS.set(record)
    try:
        report._health_findings(SimpleNamespace(), state.get)
    finally:
        timing.PASS.reset(token)
    assert not calls
    assert "found" not in state["box"]


@pytest.mark.feature("tick-health-findings-worker")
def test_health_step_declares_parent_effects_and_feature() -> None:
    step = next(step for step in report.STEPS if step.name == "health findings")
    assert step.effects == frozenset({"coordination", "host"})
    assert step.feature == FEATURE
