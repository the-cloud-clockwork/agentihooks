from collections.abc import Callable

import pytest

from scripts.ci_lab import scheduler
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
