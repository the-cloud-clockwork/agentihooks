from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_lab import leases, queue, worker
from scripts.ci_lab.units import Unit

GIB = 1024**3
LENT = 7 * GIB // 2
LINT = ("lint/format-check", "lint/lint-check", "lint/hold-dead-code", "lint/hold-the-tick-step-pattern")
TYPES = "type-gate/hold-the-strict-type-checker"


def lab(jobs: queue.Queue) -> leases.Leases:
    return leases.Leases(jobs, 120_000, lambda: 100, lambda _: None, 10)


def queued(members: Sequence[str]) -> queue.Queue:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    units = [Unit("static", member, (member,)) for member in members]
    jobs.enqueue(units, "head", queue.charged(units))
    return jobs


@pytest.mark.feature("lab-lint-memory-reserve")
def test_a_four_gib_worker_runs_lint_units_side_by_side() -> None:
    grants = lab(queued(LINT)).lease("pod", 5, frozenset(), 0, LENT, LENT)
    assert [grant.unit.members[0] for grant in grants] == list(LINT[:3])
    assert [grant.memory_bytes for grant in grants] == [GIB] * 3


@pytest.mark.feature("lab-lint-memory-reserve")
@pytest.mark.parametrize("heavy", [TYPES, "test-count/hold-the-count"])
def test_a_heavy_static_unit_keeps_its_charge_and_leaves_no_room_for_lint(heavy: str) -> None:
    [grant] = lab(queued([heavy, *LINT])).lease("pod", 5, frozenset(), 0, LENT, LENT)
    assert grant.unit.members == (heavy,)
    assert grant.memory_bytes == 3 * GIB


@pytest.mark.feature("lab-job-memory-charge")
def test_a_worker_that_runs_a_semgrep_unit_takes_a_second_one_within_its_memory() -> None:
    first, second = "semgrep/gates/rule-exceptions-only-shrink", "semgrep/scan/fail-on-findings-new-against-the-base"
    pod = lab(queued([first, second]))
    [running] = pod.lease("pod", 1, frozenset(), 0, LENT, LENT)
    [beside] = pod.lease("pod", 4, frozenset(), 0, LENT - running.memory_bytes, LENT)
    assert beside.unit.members == (second,)
    assert running.memory_bytes == beside.memory_bytes == 3 * GIB // 2


@pytest.mark.feature("lab-reaped-unit-full-charge")
@pytest.mark.parametrize(
    ("reason", "charge", "after"), [("", GIB, 4 * GIB), ("OSError: gone", GIB, GIB), ("", 5 * GIB, 5 * GIB)]
)
def test_a_unit_whose_worker_vanished_is_leased_again_at_the_full_charge(reason: str, charge: int, after: int) -> None:
    from tests.store_double import StoreDouble

    jobs = queue.Queue(StoreDouble())
    unit = Unit("static", LINT[0], (LINT[0],))
    jobs.enqueue([unit], "head", {unit.key: queue.Requirement(memory_bytes=charge)})
    pod = lab(jobs)
    [first] = pod.lease("pod", 1, frozenset(), 0, 8 * GIB, 8 * GIB)
    assert not reason or pod.crash(first.job, first.token, reason)
    assert pod.reap(first.expires_ms) == [(first.job, "pending")]
    [again] = pod.lease("pod", 1, frozenset(), 0, 8 * GIB, 8 * GIB)
    assert (first.memory_bytes, again.memory_bytes) == (charge, after)


@pytest.mark.feature("lab-lint-memory-reserve")
@pytest.mark.parametrize(
    ("members", "slots", "memory", "left"),
    [
        ((), 5, LENT, 3),
        ((), 2, LENT, 2),
        ((), 5, GIB // 2, 0),
        ((), 5, -GIB, 0),
        (LINT[:1], 5, LENT, 2),
        ((TYPES,), 5, LENT, 0),
    ],
)
def test_a_worker_offers_the_free_slots_its_memory_can_fill(
    members: tuple[str, ...], slots: int, memory: int, left: int
) -> None:
    jobs = queued(members)
    lab(jobs).lease("pod", slots, frozenset(), 0, memory, LENT)
    assert jobs.offers(0) == {"pod": (left, 100)}


@pytest.mark.feature("lab-lint-memory-reserve")
def test_a_job_stored_with_no_charge_reads_the_charge_of_its_job() -> None:
    from tests.store_double import StoreDouble

    client = StoreDouble()
    jobs = queue.Queue(client)
    units = [Unit("static", member, (member,)) for member in (LINT[0], TYPES)]
    charges: list[int] = []
    for identity in jobs.enqueue(units, "head", {}):
        client.hdel(queue._job(identity), "memory_bytes")
        record = jobs.job(identity)
        assert record is not None
        charges.append(record.requirement.memory_bytes)
    assert charges == [GIB, 3 * GIB]


@pytest.mark.feature("lab-lint-memory-reserve")
def test_a_running_lint_unit_leaves_the_worker_the_rest_of_its_memory(tmp_path: Path) -> None:
    client = Mock(spec=worker.Client)
    client.lease.return_value = []
    pod = worker.Worker(client, {}, "pod", 5, tmp_path, wait_ms=0, memory_bytes=LENT)
    grant = {
        "job": "job",
        "token": "token",
        "head": "head",
        "kind": "static",
        "key": "key",
        "members": [LINT[0]],
        "slots": 1,
        "expires_ms": 100,
        "base": "",
        "grader": "",
        "memory_bytes": GIB,
    }
    pod.running[Future()] = worker._lease(grant)
    try:
        pod.run_once()
        assert client.lease.call_args.kwargs["free_memory_bytes"] == LENT - GIB
    finally:
        pod.pool.shutdown()
