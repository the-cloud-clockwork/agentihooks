from collections.abc import Callable

import pytest

from scripts.ci_lab import budget, queue
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, LOW_BUDGET, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as lab


@pytest.mark.feature("lab-scheduler-budget-classes")
@pytest.mark.parametrize("cls", ["pull_request", "hotfix"])
def test_pull_request_and_hotfix_spend_never_sheds_queue(lab: Callable[..., Run], cls: str) -> None:
    urgent, queued = unit(1), unit(2)
    policy = budget.Policy(100.0, {"backfill": 0.5, "promotion": 0.75, "queue": 0.9})
    run = lab({HEAD_A: plan({"lint": (urgent,)}), HEAD_B: plan({"lint": (queued,)})}, spend=policy)
    if cls == "hotfix":
        run.lab.fixes.add("urgent")
    run.engine.queue.enqueue([urgent], HEAD_A, {urgent.key: queue.Requirement(slots=2)})
    run.push(HEAD_A, lane="urgent", event="pull_request", action="synchronize")
    run.tick(1000)
    (grant,) = run.lease(slots=2)
    assert grant.slots == 2
    run.finish(grant, "passed", {"seconds": 6600.0})
    run.tick(1100)
    spending = run.engine.spending
    assert spending is not None
    assert spending.spent() == 0.0
    assert spending.status() == budget.Status(1.0, ())
    run.push(HEAD_B, lane="queue", event="merge_group", action="checks_requested")
    assert not any(action.startswith("shed ") for action in run.tick(1200))
    (next_grant,) = run.lease()
    assert next_grant.unit == queued
    run.tick(1300)
    assert spending.spent() == 0.0
    assert spending.spent(cls) == 220.0
    assert f'ci_lab_core_seconds_total{{class="{cls}"}} 13200.0' in run.engine.registry.render()


@pytest.mark.feature("lab-queue-budget")
def test_merge_group_leases_after_the_shared_budget_is_spent_and_charges_queue_separately(
    lab: Callable[..., Run],
) -> None:
    queued = unit(1)
    policy = budget.Policy(100.0, {"backfill": 0.5, "promotion": 0.75, "queue": 0.9})
    run = lab({HEAD_A: plan({"lint": (queued,)})}, spend=policy)
    spending = run.engine.spending
    assert spending is not None
    spending.charge(1, 6000.0)
    run.engine.queue.enqueue([queued], HEAD_A, {queued.key: queue.Requirement(slots=2)})
    run.push(HEAD_A, lane="queue", event="merge_group", action="checks_requested")

    actions = run.tick(1000)

    assert not any(action.startswith("shed queue ") for action in actions)
    (grant,) = run.lease(slots=2)
    assert grant.unit == queued
    assert grant.slots == 2
    run.finish(grant, "passed", {"seconds": 120.0})
    run.tick(1100)
    run.tick(1200)
    assert spending.spent() == 100.0
    assert spending.spent("queue") == 4.0
    assert 'ci_lab_core_seconds_total{class="queue"} 240.0' in run.engine.registry.render()


@pytest.mark.feature("lab-slot-admission")
@pytest.mark.parametrize(
    ("cls", "event", "action"),
    [
        ("hotfix", "pull_request", "synchronize"),
        ("pull_request", "pull_request", "synchronize"),
        ("queue", "merge_group", "checks_requested"),
        ("promotion", "push", "pushed"),
        ("backfill", "backfill", "pushed"),
    ],
)
def test_every_class_leases_with_room_after_the_former_daily_allowance_was_spent(
    lab: Callable[..., Run], cls: str, event: str, action: str
) -> None:
    checked = unit(1)
    run = lab({HEAD_A: plan({"lint": (checked,)})}, spend=LOW_BUDGET)
    legacy = "agentihooks-ci:budget:1970-01-01"
    run.lab.client.set(legacy, "1000000")
    if cls == "hotfix":
        run.lab.fixes.add("admission")
    run.engine.queue.offer("worker", 1, 1000)
    run.push(HEAD_A, lane="admission", event=event, action=action)

    actions = run.tick(1000)

    assert not any(action.startswith("shed ") for action in actions)
    (grant,) = run.lease()
    assert grant.unit == checked
    assert grant.slots == 1
    run.finish(grant, "passed", {"seconds": 60.0})
    run.tick(1100)
    run.tick(1200)
    assert run.lab.client.get(legacy) == "1000000"
    assert run.lab.client.keys("agentihooks-ci:budget:*") == [legacy]
    assert f'ci_lab_core_seconds_total{{class="{cls}"}} 60.0' in run.engine.registry.render()
