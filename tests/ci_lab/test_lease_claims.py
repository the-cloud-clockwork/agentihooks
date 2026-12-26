import sys
from collections.abc import Sequence
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from scripts.ci_lab import leases, queue, requirements, scheduler
from tests.ci_lab.test_lease_api import Clock
from tests.ci_lab.test_leases import gate, unit
from tests.store_double import StoreDouble

GIB = requirements.GIB
TYPE_GATE = "type-gate/hold-the-strict-type-checker-s-errors-per-file-to-the-base-baseline"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def jobs() -> queue.Queue:
    return queue.Queue(StoreDouble())


@pytest.fixture
def lab(jobs: queue.Queue, clock: Clock) -> leases.Leases:
    return leases.Leases(jobs, ttl_ms=500, clock=clock, sleep=clock.sleep, poll_ms=50)


@pytest.mark.feature("lab-lease-skips-units-in-claim")
def test_a_worker_passes_a_unit_another_worker_is_claiming(
    jobs: queue.Queue, lab: leases.Leases, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    claim = jobs._claim  # pyright: ignore[reportPrivateUsage]
    asked: list[tuple[str, str]] = []
    beside: list[leases.Grant] = []

    def claiming(keys: Sequence[str], args: Sequence[Any], ahead: Sequence[str]) -> Any:
        asked.append((args[1], args[0]))
        if len(asked) == 1:
            beside.extend(lab.lease("w2", 1, frozenset(), 0))
        return claim(keys=keys, args=args, ahead=ahead)

    monkeypatch.setattr(jobs, "_claim", claiming)
    assert [grant.job for grant in lab.lease("w1", 1, frozenset(), 0)] == ["h1:test:a"]
    assert [grant.job for grant in beside] == ["h1:test:b"]
    assert asked == [("w1", "h1:test:a"), ("w2", "h1:test:b")]


@pytest.mark.feature("lab-lease-skips-units-in-claim")
@pytest.mark.parametrize("ending", ["refused", "raised"])
def test_a_unit_whose_claim_failed_is_leased_by_the_next_worker(
    jobs: queue.Queue, lab: leases.Leases, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    jobs.enqueue([unit("a")], "h1", {})

    def failing(**_: Any) -> int:
        if ending == "raised":
            raise ConnectionError("the store is gone")
        return 0

    with monkeypatch.context() as patched:
        patched.setattr(jobs, "_claim", failing)
        if ending == "raised":
            with pytest.raises(ConnectionError):
                lab.lease("w1", 1, frozenset(), 0)
        else:
            assert lab.lease("w1", 1, frozenset(), 0) == []
    assert [grant.job for grant in lab.lease("w2", 1, frozenset(), 0)] == ["h1:test:a"]


@pytest.mark.feature("lab-heavy-unit-room")
def test_a_worker_keeps_room_for_a_large_unit_another_worker_is_claiming(
    jobs: queue.Queue, lab: leases.Leases, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.enqueue([gate(TYPE_GATE), unit("a")], "h1", {})
    beside: list[leases.Grant] = []

    def refused(**_: Any) -> int:
        beside.extend(lab.lease("w2", 1, frozenset(), 0, 2 * GIB, 4 * GIB))
        return 0

    monkeypatch.setattr(jobs, "_claim", refused)
    lab.lease("w1", 1, frozenset(), 0, 4 * GIB, 4 * GIB)
    assert beside == []
    assert (lab.room.worker, lab.room.until_ms) == ("w2", lab.clock() + leases.ROOM_MS)


@pytest.mark.feature("lab-full-worker-walks-nothing")
def test_a_walk_ends_once_its_grants_filled_the_memory(
    jobs: queue.Queue, lab: leases.Leases, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.enqueue([gate(TYPE_GATE), unit("a"), unit("b")], "h1", {})
    met: list[str] = []
    waiting = jobs.waiting

    def walking() -> Any:
        for job, read in waiting():
            met.append(job)
            yield job, read

    monkeypatch.setattr(jobs, "waiting", walking)
    assert len(lab.lease("w1", 3, frozenset(), 0, 7 * GIB // 2, 4 * GIB)) == 1
    assert len(met) == 1


@pytest.mark.feature("lab-full-worker-walks-nothing")
def test_a_worker_with_less_memory_than_any_unit_takes_reads_no_queue(
    jobs: queue.Queue, lab: leases.Leases, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    walks: list[str] = []
    waiting = jobs.waiting
    monkeypatch.setattr(jobs, "waiting", lambda: walks.append("walk") or waiting())
    assert lab.lease("w1", 2, frozenset(), 0, requirements.LEAST - 1, 4 * GIB) == []
    assert walks == []
    assert len(lab.lease("w1", 2, frozenset(), 0, requirements.LEAST, 4 * GIB)) == 1


@pytest.mark.feature("lab-full-worker-walks-nothing")
def test_a_worker_that_filled_its_memory_gives_its_room_to_the_next(jobs: queue.Queue, lab: leases.Leases) -> None:
    jobs.enqueue([gate(TYPE_GATE), unit("a")], "h1", {})
    assert lab.lease("w1", 1, frozenset(), 0, 2 * GIB, 4 * GIB) == []
    assert len(lab.lease("w2", 1, frozenset(), 0, 2 * GIB, 4 * GIB)) == 1
    jobs.enqueue([unit("b")], "h1", {})
    assert lab.lease("w1", 1, frozenset(), 0, GIB // 2, 4 * GIB) == []
    assert lab.lease("w3", 1, frozenset(), 0, 2 * GIB, 4 * GIB) == []


@pytest.mark.feature("lab-offers-outside-turn")
def test_a_worker_offers_its_slots_while_another_write_holds_the_turn_of_the_queue(jobs: queue.Queue) -> None:
    offering = Thread(target=jobs.offer, args=("w1", 3, 1000), daemon=True)
    with jobs.turn.taken("test"):
        offering.start()
        offering.join(30)
        assert not offering.is_alive()
        assert jobs.offers(0) == {"w1": (3, 1000)}


@pytest.mark.feature("lab-scheduler-switch-interval")
def test_the_scheduler_shortens_the_thread_switch_interval_before_it_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[float] = []

    def stopping(path: Path) -> None:
        seen.append(sys.getswitchinterval())
        raise RuntimeError("far enough")

    monkeypatch.setattr(scheduler, "load_runtime", stopping)
    environ = {name: "set" for name in scheduler.GITHUB_APP_SETTINGS}
    sys.setswitchinterval(0.005)
    with pytest.raises(RuntimeError, match="far enough"):
        scheduler.main([], {**environ, scheduler.contract.RUNTIME_CONFIG: str(tmp_path / "runtime.yaml")})
    assert seen == [pytest.approx(0.0005)]
