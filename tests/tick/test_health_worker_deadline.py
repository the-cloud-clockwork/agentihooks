import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.health import compute as health_compute
from scripts.swarm.health.findings import Finding
from scripts.tick import cpu_worker, engine, registry
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context
from scripts.tick.steps import agents, budgets, experts, host, masters, report
from tests.tick.test_health_worker_path import _snapshot

pytestmark = pytest.mark.unit


def health_ready(value: object) -> int:
    return os.getpid()


def slow_health(snapshot: health_compute.Snapshot) -> list[Finding]:
    Path(snapshot.ledger["health_started"]).write_text(str(os.getpid()))
    until = time.monotonic() + 2 * budgets.budget_of("health findings")
    while time.monotonic() < until:
        sum(range(1000))
    return health_compute.compute(snapshot)


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("current", [None, [], [{"kind": "current finding"}]])
@pytest.mark.parametrize("cached", [None, [], [{"kind": "last published finding"}]])
@pytest.mark.parametrize(
    "error", [cpu_worker.WorkerError, cpu_worker.WorkerTimeout, cpu_worker.Expired, cpu_worker.Oversize]
)
def test_closing_after_worker_failure_never_requests_parent_health_compute(
    monkeypatch: pytest.MonkeyPatch, cached: Any, current: Any, error: type[cpu_worker.WorkerError]
) -> None:
    published: list[Any] = []
    failure = error("health worker failed")
    monkeypatch.setattr(report.commands, "published_findings", lambda *args: cached)
    monkeypatch.setattr(cli, "_publish_tick_status", lambda *args: published.append((args[-2], args[-1])))
    state = {"box": {"found": current}, "failure": failure, "store": object(), "slug": "sw", "doc": {}, "view": None}
    report._status_publish(cli, state.get)
    expected = current if current is not None else ([] if cached is None else cached)
    assert published == [(failure, expected)]


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("with_test_directory", [True, False])
def test_slow_health_child_expires_while_reap_and_experts_progress_without_late_publication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, with_test_directory: bool
) -> None:
    if not with_test_directory:
        monkeypatch.setattr(
            sys, "path", [entry for entry in sys.path if Path(entry).resolve() != Path(__file__).parent]
        )
    snapshot = _snapshot()
    started = tmp_path / "health-started"
    snapshot.ledger["health_started"] = str(started)
    calls: list[str] = []

    def gather(request: dict[str, Any], *, deadline: Deadline) -> Any:
        assert request["job"] == "health gather"
        assert not deadline.expired
        calls.append("health gather")
        return SimpleNamespace(snapshot=snapshot)

    def reap(*args: Any) -> list[str]:
        assert not args[-1].expired
        calls.append("reap")
        return ["reaped"]

    def seat(*args: Any) -> list[str]:
        calls.append("expert seats")
        return ["seated"]

    job = "tests.tick.test_health_worker_deadline.slow_health"
    ready_job = "tests.tick.test_health_worker_deadline.health_ready"
    worker = cpu_worker.Worker(frozenset({job, ready_job}))
    worker.run(ready_job, None, Deadline.after(30))
    child = worker._child
    assert child is not None
    monkeypatch.setattr(cpu_worker, "WORKER", worker)
    monkeypatch.setattr(cpu_worker, "HEALTH", job)
    monkeypatch.setattr(agents, "_reap", reap)
    monkeypatch.setattr(experts.SEAT.expert_seat, "run", seat)
    monkeypatch.setattr(cli.panic, "state", lambda *args: None)
    tools = replace(fake_tools(), host=SimpleNamespace(run=gather))
    state: dict[str, Any] = {
        "slug": "sw",
        "config": SimpleNamespace(),
        "store": object(),
        "view": object(),
        "doc": {},
        "box": {},
        "rows": {},
        "now_ms": 7,
        "runtime": object(),
        "tools": tools,
        "deadline": Deadline.after(budgets.budget_of("health findings")),
    }
    health = next(step for step in report.STEPS if step.name == "health findings")
    finished = Event()

    def run_health() -> None:
        try:
            health.call(None, state.get)
        finally:
            finished.set()

    thread = Thread(target=run_health, daemon=True)
    thread.start()
    try:
        ready = Deadline.after(budgets.budget_of("expert seats"))
        while not started.exists() and not ready.expired:
            assert not finished.wait(0.01)
        assert started.exists()
        assert int(started.read_text()) == child.pid != os.getpid()
        for step in (
            next(step for step in agents.STEPS if step.name == "reap"),
            next(step for step in registry.steps() if step.name == "expert seats"),
        ):
            record = engine.run_step(
                step, Context(masters._PassView(state), Deadline.after(budgets.budget_of(step.name)), tools)
            )
            assert record.outcome == engine.OK
            assert record.wall_s < budgets.budget_of(step.name)
            assert not finished.is_set()
        assert finished.wait(budgets.budget_of("health findings") + 1)
        thread.join()
        with pytest.raises(cpu_worker.WorkerTimeout) as caught:
            host.raise_held(state["box"])
        assert calls == ["health gather", "reap", "expert seats"]
        assert "found" not in state["box"]
        assert child.poll() is not None
        published: list[Any] = []
        monkeypatch.setattr(report.commands, "published_findings", lambda *args: None)
        monkeypatch.setattr(cli, "_publish_tick_status", lambda *args: published.append(args[-1]))
        closing = {**state, "box": {}, "failure": caught.value}
        report._status_publish(cli, closing.get)
        assert published == [[]]
        assert "found" not in state["box"]
    finally:
        worker.close()
        thread.join(timeout=10)
