from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import cli, command_runner, status, timing
from scripts.tick import cpu_worker
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.deadline import Deadline
from scripts.tick.steps import host, report
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_delivery import FakeHerdr
from tests.tick.test_health_worker_path import _pass

pytestmark = pytest.mark.unit


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("cached", [None, [], [{"kind": "cached finding"}]])
@pytest.mark.parametrize("stage", ["health gather", "worker", "health apply"])
@pytest.mark.parametrize("rejection", ["timeout", "deadline", "view", "doc", "box", "pass ended"])
def test_rejected_health_attempt_closes_without_synchronous_rebuild(
    monkeypatch: pytest.MonkeyPatch, cached: Any, stage: str, rejection: str
) -> None:
    state, calls, clock, record = _pass()
    parent = state["tools"].host.run
    original_box = state["box"]
    coordination = StoreCoordination(state["store"], "sw", "health test")
    state["tools"].coordination = coordination

    def reject() -> None:
        if rejection == "timeout":
            clock[0] = 10.0
            coordination.store_read("config", ("sw",), {}, deadline=state["deadline"])
        elif rejection == "deadline":
            clock[0] = 10.0
        elif rejection == "view":
            state["view"] = object()
        elif rejection == "doc":
            state["doc"] = {}
        elif rejection == "box":
            state["box"] = {}
        else:
            record["end_ms"] = 1

    def parent_run(request: dict[str, Any], *, deadline: Deadline) -> Any:
        value = parent(request, deadline=deadline)
        if request["job"] == stage:
            reject()
        return value

    def worker(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        calls.append("worker")
        if stage == "worker":
            reject()
        return cpu_worker.Reply(["child finding"], 123, 0.02)

    state["tools"].host.run = parent_run
    monkeypatch.setattr(cpu_worker.WORKER, "run", worker)
    token = timing.PASS.set(record)
    try:
        host.held(report._health_findings)(None, state.get)
    finally:
        timing.PASS.reset(token)
    failure: BaseException | None = None
    try:
        host.raise_held(original_box)
    except TimeoutError as exc:
        failure = exc
    assert (failure is not None) == (rejection == "timeout")
    assert "found" not in state["box"]
    assert "found" not in original_box
    handed: list[tuple[Any, Any]] = []
    monkeypatch.setattr(report.commands, "published_findings", lambda *args: cached)
    monkeypatch.setattr(cli, "_publish_tick_status", lambda *args: handed.append((args[-2], args[-1])))
    closing = {**state, "box": original_box, "failure": failure}
    report._status_publish(cli, closing.get)
    assert handed == [(failure, cached if cached is not None else [])]


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("failure", [None, TimeoutError("parent deadline")])
def test_tick_forwards_rejected_health_attempt_to_the_closing_publisher(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException | None,
) -> None:
    store, ledger, runtime = env
    run("sw", "create", "--repo", "/repo")
    published: list[Any] = []

    def sites(
        names: Any, state: dict[str, Any], box: Any, gate: Any, apply: Callable[..., Any], hooks: Any, shut: Any
    ) -> tuple[Any, ...]:
        box["health attempted"] = True
        if failure is not None:
            box["health failure"] = failure
            raise failure
        return ()

    def group(name: str, **state: Any) -> list[str]:
        if name == report.CLOSING_GROUP:
            report._status_publish(cli, state.get)
        return []

    def no_rebuild(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("closing recomputed health synchronously")

    monkeypatch.setattr(cli, "run_sites", sites)
    monkeypatch.setattr(cli, "run_group", group)
    monkeypatch.setattr(report.commands, "published_findings", lambda *args: None)
    monkeypatch.setattr(status, "findings", no_rebuild)
    monkeypatch.setattr(command_runner.commands, "publish", lambda *args: published.append(args[2]["findings"]))
    monkeypatch.setattr(command_runner.ledger_workspace, "mirror", lambda *args: None)
    monkeypatch.setattr(command_runner.ledger_workspace, "published", lambda *args: {})
    if failure is None:
        cli.run_tick(store, "sw", ledger, runtime, FakeHerdr({}))
    else:
        with pytest.raises(TimeoutError) as caught:
            cli.run_tick(store, "sw", ledger, runtime, FakeHerdr({}))
        assert caught.value is failure
    assert published == [[]]


@pytest.mark.feature("tick-health-findings-worker")
@pytest.mark.parametrize("failure", [RuntimeError("phase failed"), TimeoutError("phase deadline")])
@pytest.mark.parametrize("health_failure", [False, True])
def test_closing_fallback_preserves_unrelated_failure_identity(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException, health_failure: bool
) -> None:
    box = {
        "health attempted": True,
        "health failure": failure if health_failure else TimeoutError("different health failure"),
    }
    state = {"box": box, "failure": failure}
    published: list[Any] = []
    monkeypatch.setattr(report.commands, "published_findings", lambda *args: None)
    monkeypatch.setattr(cli, "_publish_tick_status", lambda *args: published.append((args[-2], args[-1])))
    report._status_publish(cli, state.get)
    assert published == [(failure, [] if health_failure else None)]
