"""The type check of a branch leases ahead of the units earlier branches still wait for, a bounded number of places,
and the units of a release gate ahead of every branch's."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.ci_lab import leases, queue
from scripts.ci_lab.requirements import GIB, MEMORY, OVERHEAD
from scripts.ci_lab.units import Priority, Unit
from tests.ci_lab.test_leases import TYPE_GATE, gate
from tests.ci_lab.test_queue import client as client
from tests.ci_lab.test_queue import found, take
from tests.ci_lab.test_queue import jobs as jobs
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, plan
from tests.ci_lab.test_scheduler import lab as lab

SCAN = "semgrep/scan/own-rules-hold-on-their-fixtures-and-the-code"
PULL = int(Priority.PULL_REQUEST)


def names(*wanted: tuple[str, str]) -> list[str]:
    return [f"{head}:static:{gate(name).key}" for head, name in wanted]


def ask(jobs: queue.Queue, head: str, *gates: str, rank: int = PULL, release: bool = False) -> list[str]:
    units = [gate(name) for name in gates]
    return jobs.enqueue(units, head, queue.charged(units, gate=release), rank=rank)


def skip_places(jobs: queue.Queue, places: int) -> None:
    key = f"{queue.PREFIX}seq"
    jobs.client.set(key, int(jobs.client.get(key)) + places)


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_branch_type_check_leases_before_the_semgrep_units_earlier_branches_wait_for(jobs: queue.Queue) -> None:
    ask(jobs, "first", TYPE_GATE, SCAN)
    ask(jobs, "second", SCAN)
    ask(jobs, "third", TYPE_GATE, SCAN)

    assert jobs.pending() == names(
        ("first", TYPE_GATE), ("third", TYPE_GATE), ("first", SCAN), ("second", SCAN), ("third", SCAN)
    )


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_worker_whose_memory_holds_one_heavy_unit_takes_the_type_check_first(jobs: queue.Queue) -> None:
    ask(jobs, "first", SCAN)
    ask(jobs, "second", TYPE_GATE)
    offered = leases.Leases(jobs, 500, lambda: 1000, lambda _: None, 50)
    room = MEMORY["static"] + OVERHEAD

    grants = offered.lease("worker", 5, frozenset(), 0, room, room)

    assert [grant.job for grant in grants] == names(("second", TYPE_GATE))
    assert room - sum(grant.memory_bytes for grant in grants) < GIB


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_unit_that_waited_the_whole_lead_is_passed_by_no_later_type_check(jobs: queue.Queue) -> None:
    ask(jobs, "old", SCAN)
    skip_places(jobs, queue.LEAD - 2)
    ask(jobs, "last", TYPE_GATE)
    ask(jobs, "young", SCAN)
    skip_places(jobs, 1)
    ask(jobs, "late", TYPE_GATE)

    assert jobs.pending() == names(("last", TYPE_GATE), ("old", SCAN), ("late", TYPE_GATE), ("young", SCAN))


@pytest.mark.feature("lab-type-check-leases-ahead")
@pytest.mark.parametrize("rank", [rank for rank in range(queue.RANKS + 1) if rank != PULL])
def test_a_type_check_of_another_class_keeps_its_place(jobs: queue.Queue, rank: int) -> None:
    ask(jobs, "first", SCAN, rank=rank)
    ask(jobs, "second", TYPE_GATE, rank=rank)

    assert jobs.pending() == names(("first", SCAN), ("second", TYPE_GATE))


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_reaped_type_check_leases_next_and_a_retried_one_keeps_its_lead(jobs: queue.Queue) -> None:
    [lost, again] = [*ask(jobs, "lost", TYPE_GATE), *ask(jobs, "again", TYPE_GATE)]
    ask(jobs, "other", SCAN)
    assert take(jobs, lost) and take(jobs, again)
    assert jobs.finish(found(jobs, again), "tok", "crash")

    assert jobs.retry(found(jobs, again))
    assert jobs.reap(found(jobs, lost), 100, 1) == "pending"

    assert jobs.pending() == [lost, again, *names(("other", SCAN))]


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_dev_push_type_check_a_branch_asks_for_takes_the_lead(jobs: queue.Queue) -> None:
    ask(jobs, "branch", SCAN)
    ask(jobs, "push", TYPE_GATE, rank=int(Priority.PROMOTION))

    assert ask(jobs, "push", TYPE_GATE) == []

    assert [job for job, _ in jobs.waiting()] == names(("push", TYPE_GATE), ("branch", SCAN))


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_the_units_of_a_release_gate_lease_before_every_branch_type_check(jobs: queue.Queue) -> None:
    ask(jobs, "branch", TYPE_GATE, SCAN)
    ask(jobs, "release", TYPE_GATE, SCAN, release=True)
    ask(jobs, "later", TYPE_GATE)
    ask(jobs, "fix", SCAN, rank=int(Priority.HOTFIX))

    assert jobs.pending() == names(
        ("fix", SCAN),
        ("release", TYPE_GATE),
        ("release", SCAN),
        ("branch", TYPE_GATE),
        ("later", TYPE_GATE),
        ("branch", SCAN),
    )


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_reaped_branch_unit_leases_after_the_units_of_a_release_gate(jobs: queue.Queue) -> None:
    [lost, types] = ask(jobs, "branch", SCAN, TYPE_GATE)
    [gone, waiting] = ask(jobs, "release", TYPE_GATE, SCAN, release=True)
    ask(jobs, "fix", SCAN, rank=int(Priority.HOTFIX))
    assert take(jobs, lost) and take(jobs, types) and take(jobs, gone)

    assert [jobs.reap(found(jobs, job), 100, 1) for job in (lost, types, gone)] == ["pending"] * 3

    assert jobs.pending() == [*names(("fix", SCAN)), gone, waiting, types, lost]


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_a_unit_a_branch_waits_for_moves_ahead_when_a_release_gate_asks_for_it(jobs: queue.Queue) -> None:
    ask(jobs, "branch", TYPE_GATE)
    ask(jobs, "head", TYPE_GATE, SCAN)
    moved = names(("head", TYPE_GATE), ("head", SCAN))

    assert ask(jobs, "head", TYPE_GATE, SCAN, release=True) == []
    assert jobs.pending() == [*moved, *names(("branch", TYPE_GATE))]
    placed = [jobs.client.zscore(f"{queue.PREFIX}pending", job) for job in moved]

    assert ask(jobs, "head", TYPE_GATE, SCAN) == []
    assert ask(jobs, "head", TYPE_GATE, SCAN, release=True) == []
    assert [jobs.client.zscore(f"{queue.PREFIX}pending", job) for job in moved] == placed


@pytest.mark.feature("lab-type-check-leases-ahead")
def test_the_scheduler_puts_a_gate_head_before_a_waiting_branch(lab: Callable[..., Run]) -> None:
    def units(head: str) -> tuple[Unit, Unit]:
        return Unit("static", f"{head[:1]}-types", (TYPE_GATE,)), Unit("static", f"{head[:1]}-scan", (SCAN,))

    plans: dict[str, Any] = {}
    for head in (HEAD_A, HEAD_B):
        types, scan = units(head)
        plans[head] = plan({"type-gate": (types,), "lint": (scan,)})
    run = lab(plans)
    run.push(HEAD_A, lane="branch", event="pull_request", action="synchronize")
    run.tick(1000)
    run.push(HEAD_B, lane="gate", event="gate")
    run.tick(2000)

    expected = [f"{head}:static:{unit.key}" for head in (HEAD_B, HEAD_A) for unit in units(head)]
    assert run.engine.queue.pending() == expected
