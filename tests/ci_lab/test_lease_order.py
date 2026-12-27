from collections.abc import Sequence
from typing import Any

import pytest

from scripts.ci_lab import leases, queue
from scripts.ci_lab.units import Priority, Unit
from tests.ci_lab.test_leases import clock as clock
from tests.ci_lab.test_leases import found, gate, unit
from tests.ci_lab.test_leases import jobs as jobs
from tests.ci_lab.test_leases import lab as lab
from tests.ci_lab.test_leases import server as server

GIB = 1024**3
HOTFIX, PULL, MERGE, DEV, SWEEP = (int(tier) for tier in Priority)


def add(jobs: queue.Queue, head: str, keys: Sequence[str], rank: int, **need: Any) -> None:
    units = [unit(key) for key in keys]
    jobs.enqueue(units, head, {item.key: queue.Requirement(**need) for item in units}, rank=rank)


def names(lab: leases.Leases, polls: int, slots: int = 1, memory: int = 64 * GIB) -> list[str]:
    granted = [grant for _ in range(polls) for grant in lab.lease("w1", slots, frozenset(), 0, memory, 64 * GIB)]
    return [grant.job.replace(":test:", "-") for grant in granted]


@pytest.mark.feature("lab-lease-dev-first")
def test_dev_leases_before_pull_requests_which_keep_one_place_in_four_while_dev_waits(
    jobs: queue.Queue, lab: leases.Leases
) -> None:
    add(jobs, "sweep", "a", SWEEP)
    add(jobs, "pull", "abcde", PULL)
    add(jobs, "dev", "abcdef", DEV)
    add(jobs, "group", "a", MERGE)
    add(jobs, "main", "a", PULL, gate=True)
    add(jobs, "fix", "a", HOTFIX)

    first = ["fix-a", "main-a", "group-a", "dev-a", "pull-a", "dev-b", "dev-c", "dev-d", "pull-b", "dev-e", "dev-f"]
    assert names(lab, 11) == first
    assert names(lab, 9) == ["pull-c", "pull-d", "pull-e", "sweep-a"]


@pytest.mark.feature("lab-lease-dev-first")
def test_one_poll_of_many_slots_shares_them_the_same_way(jobs: queue.Queue, lab: leases.Leases) -> None:
    add(jobs, "pull", "abc", PULL)
    add(jobs, "dev", "abcdef", DEV)

    want = ["dev-a", "dev-b", "dev-c", "pull-a", "dev-d", "dev-e", "dev-f", "pull-b", "pull-c"]
    assert names(lab, 1, slots=9) == want


@pytest.mark.feature("lab-lease-dev-first")
def test_a_pull_request_that_comes_after_a_run_of_dev_checks_gets_the_next_place(
    jobs: queue.Queue, lab: leases.Leases
) -> None:
    add(jobs, "dev", "abcdefgh", DEV)
    assert names(lab, 5) == ["dev-a", "dev-b", "dev-c", "dev-d", "dev-e"]

    add(jobs, "pull", "ab", PULL)

    assert names(lab, 5) == ["pull-a", "dev-f", "dev-g", "dev-h", "pull-b"]


@pytest.mark.feature("lab-lease-dev-first")
def test_a_pull_request_check_too_large_for_the_worker_leaves_its_place_to_dev_and_keeps_its_turn(
    jobs: queue.Queue, lab: leases.Leases
) -> None:
    add(jobs, "dev", "abcde", DEV, memory_bytes=GIB)
    assert names(lab, 3) == ["dev-a", "dev-b", "dev-c"]
    add(jobs, "pull", "a", PULL, memory_bytes=3 * GIB)
    lab.room.keep("another", lab.clock())

    assert names(lab, 1, memory=2 * GIB) == ["dev-d"]
    assert names(lab, 2, memory=4 * GIB) == ["pull-a", "dev-e"]


@pytest.mark.feature("lab-lease-dev-first")
def test_a_reaped_unit_and_a_type_check_stay_in_the_part_of_their_class(jobs: queue.Queue) -> None:
    types = gate("type-gate/check")
    for head, rank, gated in (
        ("pull", PULL, False),
        ("main", PULL, True),
        ("group", MERGE, False),
        ("dev", DEV, False),
    ):
        add(jobs, head, "ab", rank, gate=gated)
        assert jobs.claim(found(jobs, f"{head}:test:b"), "w1", "t", 100, 0)
        assert jobs.reap(found(jobs, f"{head}:test:b"), 100, 1) == "pending"
    add(jobs, "merged", "a", MERGE)
    jobs.demote("merged")
    jobs.enqueue([types], "pull", {}, rank=PULL)
    add(jobs, "sweep", "ab", SWEEP)
    assert jobs.claim(found(jobs, "sweep:test:b"), "w1", "t", 100, 0)
    assert jobs.reap(found(jobs, "sweep:test:b"), 100, 1) == "pending"

    order = [job.replace(":test:", "-") for job, _ in jobs.waiting()]

    pulls = [job for job in order if job.startswith("pull")]
    assert pulls == ["pull-b", f"pull:static:{types.key}", "pull-a"]
    ahead = ["main-b", "main-a", "group-b", "group-a", "merged-a", "dev-b", "dev-a"]
    assert [job for job in order if not job.startswith("pull")] == [*ahead, "sweep-b", "sweep-a"]
    assert [place for place, job in enumerate(order) if job in pulls] == [0, 4, 8]


@pytest.mark.feature("lab-lease-dev-first")
def test_a_granted_place_counts_whatever_the_queue_kept_of_the_job(jobs: queue.Queue) -> None:
    add(jobs, "dev", "abcd", DEV)
    add(jobs, "pull", "a", PULL)
    for key in "abc":
        assert jobs.claim(found(jobs, f"dev:test:{key}"), "w1", "t", 100, 0)

    assert [job for job, _ in jobs.waiting()] == ["pull:test:a", "dev:test:d"]


@pytest.mark.feature("lab-lease-dev-first")
@pytest.mark.parametrize(
    ("before", "after", "kept"),
    [
        ((PULL, False), (DEV, False), DEV),
        ((DEV, False), (PULL, False), DEV),
        ((MERGE, False), (PULL, False), MERGE),
        ((DEV, False), (PULL, True), PULL),
        ((PULL, True), (DEV, False), PULL),
        ((SWEEP, False), (PULL, False), PULL),
        ((PULL, False), (HOTFIX, False), HOTFIX),
    ],
)
def test_a_waiting_unit_two_grades_need_leases_with_the_one_that_goes_first(
    jobs: queue.Queue, before: tuple[int, bool], after: tuple[int, bool], kept: int
) -> None:
    shared: Unit = unit("s")
    for rank, gated in (before, after):
        jobs.enqueue([shared], "head", {shared.key: queue.Requirement(gate=gated)}, rank=rank)

    assert found(jobs, "head:test:s").rank == kept
    add(jobs, "other", "a", DEV)
    first = "head-s" if (kept, True) in (before, after) or kept in (HOTFIX, MERGE, DEV) else "other-a"
    assert next(jobs.waiting())[0].replace(":test:", "-") == first
