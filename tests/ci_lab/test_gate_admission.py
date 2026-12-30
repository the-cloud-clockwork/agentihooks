from collections.abc import Callable
from unittest.mock import Mock

import pytest

from scripts.ci_lab import scheduler
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab


@pytest.mark.feature("lab-slot-admission")
def test_urgent_admission_skips_capacity_reads_and_still_prunes_offers(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    queue = run.engine.queue
    read = Mock(wraps=queue.pending_slots)
    prune = Mock(wraps=queue.prune)
    monkeypatch.setattr(queue, "pending_slots", read)
    monkeypatch.setattr(queue, "prune", prune)
    queue.offer("expired", 3, 0)
    run.push(HEAD_A)
    run.tick(scheduler.READY_MS + 1)
    assert queue.pending() == [scheduler.job_id(HEAD_A, unit(1))]
    read.assert_not_called()
    prune.assert_called_once_with(1)
    assert queue.offers(0) == {}


@pytest.mark.feature("lab-slot-admission")
def test_backfill_reads_capacity_after_urgent_units_once_without_counting_them_twice(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    urgent, first, second = (unit(number) for number in range(1, 4))
    run = lab({HEAD_A: plan({"lint": (urgent,)}), HEAD_B: plan({"lint": (first, second)})})
    queue = run.engine.queue
    pending = queue.pending_slots
    snapshots: list[list[str]] = []

    def read() -> dict[str, int]:
        snapshots.append(queue.pending())
        return pending()

    prune = Mock(wraps=queue.prune)
    monkeypatch.setattr(queue, "pending_slots", read)
    monkeypatch.setattr(queue, "prune", prune)
    queue.offer("worker", 2, 1000)
    run.push(HEAD_A, lane="urgent")
    run.push(HEAD_B, lane="backfill", event="backfill")
    run.tick(1000)
    urgent_job = scheduler.job_id(HEAD_A, urgent)
    assert snapshots == [[urgent_job]]
    assert queue.pending() == [urgent_job, scheduler.job_id(HEAD_B, first)]
    prune.assert_called_once_with(1000 - scheduler.READY_MS)
