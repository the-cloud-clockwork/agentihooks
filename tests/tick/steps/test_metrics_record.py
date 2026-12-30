from typing import Any

import pytest

from scripts.swarm import metrics
from scripts.tick import cpu_worker, registry
from scripts.tick.deadline import Deadline
from scripts.tick.steps import RAISED, CallStep, PassBox


@pytest.mark.feature("metrics-report-process")
def test_metrics_record(monkeypatch: pytest.MonkeyPatch) -> None:
    failure = cpu_worker.WorkerError("metrics child died")
    box: dict[str, Any] = {"found": []}
    values: dict[str, Any] = {
        "slug": "scratch",
        "store": None,
        "doc": {"tasks": []},
        "box": box,
        "view": object(),
        "ledger": None,
        "count": 1,
        "deadline": Deadline.after(30),
    }

    def failed(*args: object) -> list[str]:
        raise failure

    monkeypatch.setattr(metrics, "record_pass", failed)
    step = next(step for step in registry.steps() if step.name == "metrics record")
    assert isinstance(step, CallStep)
    assert step.call(None, values.__getitem__) == []
    assert box[RAISED] is failure


@pytest.mark.feature("metrics-report-process")
@pytest.mark.parametrize(("has_findings", "has_view"), [(False, True), (True, False), (False, False)])
def test_metrics_collect_independent_sources_when_optional_inputs_are_unavailable(
    monkeypatch: pytest.MonkeyPatch, has_findings: bool, has_view: bool
) -> None:
    box: dict[str, Any] = PassBox({"found": []} if has_findings else {})
    values: dict[str, Any] = {
        "slug": "scratch",
        "store": None,
        "doc": {"tasks": []},
        "box": box,
        "view": object() if has_view else None,
        "ledger": None,
        "count": 1,
        "deadline": Deadline.after(30),
    }
    collected: list[metrics.metrics_swarm.TickInput] = []

    def collect(*args: Any) -> list[str]:
        collected.append(args[-1])
        return []

    monkeypatch.setattr(metrics, "record_pass", collect)
    step = next(step for step in registry.steps() if step.name == "metrics record")
    assert isinstance(step, CallStep)

    lines = step.call(None, values.__getitem__)

    assert RAISED not in box, repr(box.get(RAISED))
    assert len(collected) == 1
    snapshot = collected[0]
    assert snapshot.doc == {"tasks": []}
    assert snapshot.findings == []
    assert snapshot.view is values["view"]
    assert RAISED not in box
    assert any("health findings unavailable" in line for line in lines) is (not has_findings)
    assert any("pull request view unavailable" in line for line in lines) is (not has_view)


@pytest.mark.feature("metrics-report-process")
@pytest.mark.parametrize("health_outcome", ["failed", "dropped"])
def test_the_metrics_engine_collects_after_optional_health_work_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, health_outcome: str
) -> None:
    from threading import Event

    from scripts.tick import engine, pool, sites
    from scripts.tick.step import Context, Domain
    from scripts.tick.steps import pass_domains
    from scripts.tick.steps.host import held

    box = PassBox()
    values: dict[str, Any] = {
        "slug": "scratch",
        "store": None,
        "doc": {"tasks": []},
        "view": None,
        "ledger": None,
        "count": 1,
    }

    class View:
        def read(self, domain: Domain, key: str) -> object | None:
            return box if key == "box" else values.get(key)

    order: list[str] = []
    collected: list[metrics.metrics_swarm.TickInput] = []
    records: list[engine.StepRecord] = []
    finished = Event()

    def health(_cli: Any, _get: Any) -> None:
        order.append("health")
        raise RuntimeError("health result unavailable")

    def collect(*args: Any) -> list[str]:
        order.append("metrics")
        collected.append(args[-1])
        return []

    def complete(rows: tuple[engine.StepRecord, ...]) -> None:
        records.extend(rows)
        finished.set()

    monkeypatch.setattr(metrics, "record_pass", collect)
    monkeypatch.setattr(engine, "resting", lambda *args: frozenset())
    step = next(step for step in registry.steps() if step.name == "metrics record")
    health_step = CallStep(
        "health findings", "wrapper events", held(health), writes=pass_domains("found"), lane=step.lane
    )
    groups = (health_step.group, step.group)
    graph = registry.site_edges((health_step, step), groups)
    state = sites.TickSites(values, box, {}, lambda: 1)
    gate = engine.SiteGate({}, state.shut, sites=groups)
    view = View()
    with pool.running(critical_s=2.0, slow_s=0.0 if health_outcome == "dropped" else 2.0, reserves={}):
        engine.run_graph(graph, Context(view, Deadline.after(5.0)), finished=complete, gate=gate)
        assert finished.wait(10.0)

    assert len(collected) == 1
    assert order == (["health", "metrics"] if health_outcome == "failed" else ["metrics"])
    assert health_step.name in graph[-1].needs
    result = next(row for row in records if row.name == step.name)
    assert not result.skipped and not result.abandoned
    assert collected[0].view is None
    assert collected[0].findings == []
