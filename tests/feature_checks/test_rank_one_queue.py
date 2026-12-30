"""The fresh session check that the rank pass reads the focus queue once whatever the number of open tasks."""

from typing import Any

import pytest

from scripts.feature_checks import rank_one_queue
from scripts.swarm import dispatcher, freeze, fresh_proof, readiness

pytestmark = pytest.mark.unit


@pytest.mark.feature("quota-notice-per-pass-work")
def test_the_registered_check_holds() -> None:
    assert fresh_proof.CHECKS["rank-pass-one-queue"] is rank_one_queue.once
    assert rank_one_queue.once() is True


@pytest.mark.feature("quota-notice-per-pass-work")
def test_the_check_fails_once_each_open_task_reads_the_queue_again(monkeypatch: pytest.MonkeyPatch) -> None:
    def per_task(known: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any], fix: str, *_: object) -> set[str]:
        return {task_id for task_id, row in known.items() if readiness.ready(row, known, doc, graph, fix)}

    monkeypatch.setattr(dispatcher, "_claimable", per_task)
    assert rank_one_queue.once() is False


@pytest.mark.feature("quota-notice-per-pass-work")
def test_the_check_fails_once_work_outside_the_focus_can_be_claimed(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(*_: object) -> None:
        return None

    monkeypatch.setattr(freeze, "admitted", nothing)
    assert rank_one_queue.once() is False
