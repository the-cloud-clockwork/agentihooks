"""A lease call that finds nothing among tens of thousands of waiting jobs ends inside its wait, and no walk reads again
what another one read."""

import time
from collections import Counter
from collections.abc import Iterator, Sequence
from threading import Event, Thread
from typing import Any

import pytest

from scripts.ci_lab import lease_times, leases, queue, requirements
from scripts.ci_lab.units import Unit
from scripts.feature_checks import lab_shared_walks
from scripts.swarm import fresh_proof
from tests.ci_lab.test_lease_api import Clock
from tests.ci_lab.test_leases import unit
from tests.store_double import StoreDouble

GIB = requirements.GIB
WAITING = 30_000
WAIT_MS = 5_000
ANSWER_MS = 500


class Slow(queue.Queue):
    """A queue whose store answers each read of records and each offer after a while of the clock."""

    def __init__(self, clock: Clock, answer_ms: int = ANSWER_MS, offer_ms: int = ANSWER_MS) -> None:
        super().__init__(StoreDouble())
        self.clock, self.answer_ms, self.offer_ms = clock, answer_ms, offer_ms
        self.asked: Counter[str] = Counter()

    def jobs(self, jobs: Sequence[str]) -> Iterator[queue.Job | None]:
        self.asked.update(jobs)
        self.clock.now += self.answer_ms if jobs else 0
        return super().jobs(jobs)

    def offer(self, worker: str, free_slots: int, at_ms: int) -> None:
        self.clock.now += self.offer_ms
        super().offer(worker, free_slots, at_ms)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _lab(jobs: queue.Queue, clock: Clock) -> leases.Leases:
    return leases.Leases(jobs, ttl_ms=500, clock=clock, sleep=clock.sleep, poll_ms=500)


def _heavy(count: int) -> list[Unit]:
    return [Unit(kind="mutant", key=f"m{number:05}", members=(f"scripts/m{number:05}.py",)) for number in range(count)]


@pytest.mark.feature("lab-empty-lease-inside-its-wait")
@pytest.mark.timeout(120)
def test_an_empty_call_over_a_live_size_queue_ends_inside_its_wait_and_reads_each_job_once(clock: Clock) -> None:
    jobs = Slow(clock)
    names = jobs.enqueue(_heavy(WAITING), "head", {})
    lab = _lab(jobs, clock)
    lab.room.keep("another", clock() + 1_000_000)
    calls = list[lease_times.Call]()
    while not calls or calls[-1].past < WAITING:
        began = clock()
        with lease_times.reported("w1") as call:
            assert lab.lease("w1", 3, frozenset(), WAIT_MS, 3 * GIB // 2, 15 * GIB // 2) == []
        assert clock() - began <= WAIT_MS
        calls.append(call)
        assert len(calls) < 12
    assert jobs.asked == Counter(names)


@pytest.mark.feature("lab-empty-lease-inside-its-wait")
def test_a_worker_whose_offer_took_most_of_the_wait_still_gets_the_unit_that_fits(clock: Clock) -> None:
    jobs = Slow(clock, answer_ms=1_000, offer_ms=4_500)
    [name] = jobs.enqueue([unit("a")], "head", {})
    assert [grant.job for grant in _lab(jobs, clock).lease("w1", 1, frozenset(), WAIT_MS)] == [name]


@pytest.mark.feature("lab-empty-lease-inside-its-wait")
def test_an_empty_call_offers_the_slots_of_its_worker_once(clock: Clock) -> None:
    jobs = queue.Queue(StoreDouble())
    offers = list[tuple[int, int]]()
    offer = jobs.offer

    def offered(worker: str, free_slots: int, at_ms: int) -> None:
        offers.append((free_slots, at_ms))
        offer(worker, free_slots, at_ms)

    jobs.offer = offered
    lab = _lab(jobs, clock)
    assert lab.lease("w1", 3, frozenset(), 1_000) == []
    assert offers == [(3, 1_000)]
    jobs.enqueue([unit("a")], "head", {})
    assert len(lab.lease("w1", 3, frozenset(), 0)) == 1
    assert offers == [(3, 1_000), (3, 2_000), (2, 2_000)]


@pytest.mark.feature("lab-empty-lease-inside-its-wait")
def test_a_call_begins_no_further_walk_that_would_outlast_its_wait(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = queue.Queue(StoreDouble())
    walks = list[int]()

    def walking() -> Iterator[Any]:
        walks.append(clock())
        clock.now += 900
        return iter(())

    monkeypatch.setattr(jobs, "waiting", walking)
    assert _lab(jobs, clock).lease("w1", 1, frozenset(), WAIT_MS) == []
    assert walks == [1_000, 2_400, 3_800]
    assert clock() <= 1_000 + WAIT_MS


@pytest.mark.feature("lab-walks-share-reads")
def test_a_walk_reads_nothing_a_walk_beside_it_read_meanwhile(clock: Clock) -> None:
    jobs = Slow(clock)
    names = jobs.enqueue([unit(f"{number:04}") for number in range(3 * queue.BATCH)], "head", {}, rank=1)
    first, second = jobs.waiting(), jobs.waiting()
    assert (next(first)[0], next(second)[0]) == (names[0], names[0])
    assert [name for name, _ in first] == names[1:]
    assert [(name, job.id) for name, read in second if (job := read())] == [(name, name) for name in names[1:]]
    assert [name for name, _ in jobs.waiting()] == names
    assert jobs.asked == Counter(names)


@pytest.mark.feature("lab-walks-share-reads")
def test_two_walks_that_need_the_same_jobs_at_once_read_them_once(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = queue.Queue(StoreDouble())
    names = jobs.enqueue([unit("a"), unit("b")], "head", {}, rank=1)
    asked, beside, ordered = list[str](), list[str](), list[bool]()
    both = Event()
    read, zrange = jobs.jobs, jobs.client.zrange
    other = Thread(target=lambda: beside.extend(name for name, _ in jobs.waiting()), daemon=True)

    def ordering(*given: Any, **options: Any) -> Any:
        ordered.append(True)
        if len(ordered) == 2:
            both.set()
        return zrange(*given, **options)

    def reading(wanted: Sequence[str]) -> Iterator[queue.Job | None]:
        asked.extend(wanted)
        if len(ordered) == 1:
            other.start()
            assert both.wait(30)
            time.sleep(0.5)
        return read(wanted)

    monkeypatch.setattr(jobs.client, "zrange", ordering)
    monkeypatch.setattr(jobs, "jobs", reading)
    assert [name for name, _ in jobs.waiting()] == names
    other.join(30)
    assert beside == names
    assert asked == names


@pytest.mark.feature("lab-walks-share-reads")
def test_two_walks_that_meet_a_lost_connection_at_once_read_the_queue_again_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = queue.Queue(StoreDouble())
    names = jobs.enqueue([unit("a"), unit("b")], "head", {}, rank=1)
    asked, beside, forgotten = list[str](), list[str](), list[bool]()
    read = jobs.jobs
    other = Thread(target=lambda: beside.extend(name for name, _ in jobs.waiting()), daemon=True)

    def forgetting() -> None:
        forgotten.append(True)
        if len(forgotten) == 1:
            other.start()
            time.sleep(0.5)

    def reading(wanted: Sequence[str]) -> Iterator[queue.Job | None]:
        asked.extend(wanted)
        return read(wanted)

    monkeypatch.setattr(jobs.client, "cuts", lambda: 1)
    monkeypatch.setattr(jobs.client, "forget", forgetting)
    monkeypatch.setattr(jobs, "jobs", reading)
    assert [name for name, _ in jobs.waiting()] == names
    other.join(30)
    assert beside == names
    assert [name for name, _ in jobs.waiting()] == names
    assert asked == names
    assert forgotten == [True]


@pytest.mark.feature("lab-walks-share-reads")
def test_a_job_that_moved_is_read_again_at_its_new_place(clock: Clock) -> None:
    jobs = Slow(clock)
    names = jobs.enqueue([unit("a"), unit("b")], "head", {}, rank=3)
    slow = jobs.waiting()
    assert next(slow)[0] == names[0]
    jobs.enqueue([unit("b")], "head", {}, rank=0)
    assert [(job.id, job.rank) for _, read in jobs.waiting() if (job := read())] == [(names[1], 0), (names[0], 3)]
    assert jobs.asked == {names[0]: 1, names[1]: 2}


@pytest.mark.feature("lab-offers-stored-together")
@pytest.mark.parametrize("failing", [False, True])
def test_the_offers_that_wait_at_the_same_time_are_stored_as_one_write(
    monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    jobs = queue.Queue(StoreDouble())
    writes, raised = list[int](), list[ConnectionError]()
    hset = jobs.client.hset

    def counted(name: str, *given: Any, mapping: dict[str, str] | None = None) -> Any:
        writes.append(len(mapping or given[::2]))
        if failing and len(writes) == 1:
            raise ConnectionError("the store is gone")
        return hset(name, *given, mapping=mapping)

    def offering(number: int) -> None:
        try:
            jobs.offer(f"w{number}", number, 1000)
        except ConnectionError as error:
            raised.append(error)

    monkeypatch.setattr(jobs.client, "hset", counted)
    waiting = [Thread(target=offering, args=(number,), daemon=True) for number in range(6)]
    with jobs.offering:
        for one in waiting:
            one.start()
        time.sleep(0.5)
    for one in waiting:
        one.join(30)
    assert jobs.offers(0) == {f"w{number}": (number, 1000) for number in range(6)}
    assert len(raised) == failing
    assert len(writes) <= 2 + failing


@pytest.mark.feature("lab-walks-share-reads")
def test_the_registered_check_fails_once_a_walk_keeps_its_reads_to_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    check = lab_shared_walks.shared
    assert fresh_proof.CHECKS["lab-walks-share-reads"] is check
    assert check()
    order: Any = getattr(queue.Queue, "_order")

    def alone(jobs: queue.Queue) -> Any:
        placed, read = order(jobs)
        return placed, {**read}

    monkeypatch.setattr(queue.Queue, "_order", alone)
    assert not check()
