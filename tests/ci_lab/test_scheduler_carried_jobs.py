from collections.abc import Callable, Mapping
from typing import Any

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.queue import Queue
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab


@pytest.mark.feature("lab-carried-jobs-held")
def test_a_newer_head_gets_a_new_job_for_a_unit_whose_job_the_queue_lost_and_takes_over_the_running_one(
    lab: Callable[..., Run],
) -> None:
    running, lost = unit(1), unit(2)
    run = lab({head: plan({"lint": (running, lost)}) for head in (HEAD_A, HEAD_B)})
    run.push(HEAD_A)
    run.tick(1000)
    grant = run.lease()[0]
    assert grant.unit == running
    assert run.engine.queue.drop(HEAD_A) == [scheduler.job_id(HEAD_A, lost)]
    run.push(HEAD_B)
    run.tick(1100)
    units = run.grade(HEAD_B).units
    assert (units[ref(running)].job, units[ref(running)].outcome) == (grant.job, "")
    assert (units[ref(lost)].job, units[ref(lost)].outcome) == (scheduler.job_id(HEAD_B, lost), "")
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_B, lost)]
    run.finish(grant, "passed", {})
    again = run.lease(slots=2)
    assert [item.unit for item in again] == [lost]
    run.finish(again[0], "passed", {})
    run.tick(1200)
    assert run.grade(HEAD_B).conclusion == "success"


@pytest.mark.feature("lab-carried-jobs-held")
def test_the_jobs_the_queue_holds_are_told_in_one_read_whatever_their_state(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    items = tuple(unit(number) for number in range(1, 5))
    run = lab({HEAD_A: plan({"lint": items})})
    run.push(HEAD_A)
    run.tick(1000)
    finished, _ = run.lease(slots=2)
    run.finish(finished, "passed", {})
    jobs = {ref(item): scheduler.job_id(HEAD_A, item) for item in items}
    opened: list[bool] = []
    pipeline = run.lab.client.pipeline

    def counted(transaction: bool = True) -> Any:
        opened.append(transaction)
        return pipeline(transaction=transaction)

    monkeypatch.setattr(run.lab.client, "pipeline", counted)
    assert run.engine.queue.held({**jobs, "static:gone": "gone"}) == jobs
    assert opened == [False]
    assert run.engine.queue.held({}) == {}
    assert opened == [False]


@pytest.mark.feature("lab-carried-jobs-held")
@pytest.mark.parametrize("fault", ["", "lost job taken over", "running job left out"])
def test_the_registered_check_fails_once_a_newer_head_does_not_take_over_exactly_the_held_jobs(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_carried_jobs
    from scripts.swarm import fresh_proof

    def every(queue: Queue, jobs: Mapping[str, str]) -> dict[str, str]:
        return dict(jobs)

    def none(queue: Queue, jobs: Mapping[str, str]) -> dict[str, str]:
        return {}

    if fault:
        monkeypatch.setattr(Queue, "held", every if fault == "lost job taken over" else none)
    assert lab_carried_jobs.held_only() is not bool(fault)
    assert fresh_proof.CHECKS["lab-carried-jobs-held"] is lab_carried_jobs.held_only
