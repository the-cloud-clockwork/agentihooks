from typing import Any

import pytest

from scripts.swarm import metrics
from scripts.tick import cpu_worker, registry
from scripts.tick.deadline import Deadline
from scripts.tick.steps import RAISED, CallStep


@pytest.mark.feature("metrics-report-process")
def test_a_dead_metrics_child_is_kept_as_the_pass_failure(monkeypatch: pytest.MonkeyPatch) -> None:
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
