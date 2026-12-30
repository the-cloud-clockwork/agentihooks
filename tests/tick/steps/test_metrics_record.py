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
