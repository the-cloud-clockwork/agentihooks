import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest

from scripts.ci_lab import queue, queue_steps
from scripts.inbox.record_store import RecordStore
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_leases import unit
from tests.store_double import StoreDouble

GRACE_S = 0.2


class Store:
    """Counts the stored steps. The first one after `hold` waits in the store until every other write has asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.steps: list[int] = []
        self.first, self.asked = Event(), Event()
        self.holding = False
        self.error: Exception | None = None
        transact = RecordStore.transact

        def counted(store: RecordStore, calls: list[Any], watched: Any = None) -> list[Any]:
            if not self.holding:
                return transact(store, calls, watched)
            self.steps.append(len(calls))
            if len(self.steps) == 1:
                self.first.set()
                assert self.asked.wait(30)
                time.sleep(GRACE_S)
            elif self.error is not None:
                raise self.error
            return transact(store, calls, watched)

        monkeypatch.setattr(RecordStore, "transact", counted)

    def together(self, ahead: Callable[[], object], *writes: Callable[[], Any]) -> list[Future[Any]]:
        """Start the writes while the one ahead is being stored; return them once all have ended."""
        self.holding = True
        with ThreadPoolExecutor(len(writes) + 1) as pool:
            leading = pool.submit(ahead)
            assert self.first.wait(30)
            started = [Event() for _ in writes]

            def run(asked: Event, write: Callable[[], Any]) -> Any:
                asked.set()
                return write()

            running = [pool.submit(run, asked, write) for asked, write in zip(started, writes)]
            assert all(asked.wait(30) for asked in started)
            self.asked.set()
        assert leading.result()
        self.holding = False
        return running


@pytest.fixture
def jobs() -> queue.Queue:
    return queue.Queue(StoreDouble())


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    return Store(monkeypatch)


def leased(jobs: queue.Queue, *keys: str) -> list[str]:
    names = jobs.enqueue([unit(key) for key in keys], "h1", {})
    for name in names:
        job = jobs.job(name)
        assert job is not None and jobs.claim(job, "w0", "tok", 100, 50)
    return names


@pytest.mark.feature("lab-queue-writes-together")
def test_writes_that_wait_for_the_turn_are_stored_together(jobs: queue.Queue, store: Store) -> None:
    ahead, *names = leased(jobs, *"abcdef")
    extended = store.together(
        lambda: jobs.extend(ahead, "tok", 200), *(lambda name=name: jobs.extend(name, "tok", 300) for name in names)
    )
    assert [write.result() for write in extended] == [True] * 5
    assert sum(store.steps) == 6
    assert len(store.steps) <= 3
    assert jobs.expired(200) == [ahead]
    assert set(jobs.expired(300)) == {ahead, *names}


@pytest.mark.feature("lab-queue-writes-together")
@pytest.mark.parametrize(("workers", "units", "allowed"), [("xy", "b", 4), ("xx", "bc", 1)])
def test_claims_stored_together_grant_no_unit_twice_and_no_memory_twice(
    jobs: queue.Queue, store: Store, workers: str, units: str, allowed: int
) -> None:
    [ahead] = leased(jobs, "a")
    names = jobs.enqueue([unit(key) for key in units], "h2", {})
    wanted = [jobs.job(name) for name in (names * 2)[:2]]
    needed = 1024**3

    def claim(job: Any, worker: str) -> Any:
        change = jobs._claim  # pyright: ignore[reportPrivateUsage]
        sets = [queue._head(job.head, state) for state in ("pending", "leased")]  # pyright: ignore[reportPrivateUsage]
        named = [queue._key(name) for name in ("pending", "leased")]  # pyright: ignore[reportPrivateUsage]
        record = queue._job(job.id)  # pyright: ignore[reportPrivateUsage]
        args = [job.id, worker, worker, 900, 50, allowed * needed, needed, queue._job(""), needed]  # pyright: ignore[reportPrivateUsage]
        return change(keys=[record, *named, *sets], args=args)

    claims = store.together(
        lambda: jobs.extend(ahead, "tok", 200),
        *(lambda job=job, worker=worker: claim(job, worker) for job, worker in zip(wanted, workers)),
    )
    assert sorted(write.result() for write in claims) == [0, 1]
    assert len(jobs.leased()) == 2


@pytest.mark.feature("lab-queue-writes-together")
def test_a_write_that_breaks_in_a_common_step_fails_alone(jobs: queue.Queue, store: Store) -> None:
    ahead, *names = leased(jobs, *"abc")

    def broken(redis: Any, keys: Sequence[str], args: Sequence[Any]) -> int:
        raise ValueError("a broken change")

    extend = jobs._extend  # pyright: ignore[reportPrivateUsage]
    change = queue_steps.Change(jobs.client, broken, jobs.turn, extend.joined)
    writes = store.together(
        lambda: jobs.extend(ahead, "tok", 200),
        lambda: jobs.extend(names[0], "tok", 300),
        lambda: change(keys=[], args=[]),
        lambda: jobs.extend(names[1], "tok", 300),
    )
    assert (writes[0].result(), writes[2].result()) == (True, True)
    with pytest.raises(ValueError, match="a broken change"):
        writes[1].result()
    assert set(jobs.expired(300)) == {ahead, *names}
    assert jobs.extend(ahead, "tok", 400)


@pytest.mark.feature("lab-queue-writes-together")
def test_a_common_step_without_an_answer_fails_each_write_and_is_not_repeated(jobs: queue.Queue, store: Store) -> None:
    ahead, *names = leased(jobs, *"abc")
    store.error = StoreSilent("nats did not answer")
    writes = store.together(
        lambda: jobs.extend(ahead, "tok", 200), *(lambda name=name: jobs.extend(name, "tok", 300) for name in names)
    )
    for write in writes:
        with pytest.raises(StoreSilent):
            write.result()
    assert sum(store.steps) == 3
    assert jobs.extend(names[0], "tok", 400)
