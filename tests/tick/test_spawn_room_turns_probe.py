from collections.abc import Iterator
from threading import Event, Thread

import pytest

from tests.tick import test_spawn_room as room

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("spawn-room-turns")]

TESTS = (
    room.test_spawn_still_runs_with_its_reserve_when_the_steps_it_needs_are_slow,
    room.test_a_step_spawn_does_not_need_keeps_the_whole_lane,
    room.test_a_need_through_another_step_is_held_back_by_the_reserve_too,
    room.test_the_reserve_reaches_a_slow_step_of_an_earlier_site_through_its_site_edge,
    room.test_spawn_starts_when_its_needs_are_cut_while_a_step_it_does_not_need_still_runs,
    room.test_a_step_spawn_does_not_need_is_dropped_after_a_need_the_reserve_cut,
)


def _spin(stop: Event) -> None:
    while not stop.is_set():
        sum(range(1000))


@pytest.fixture(scope="module", autouse=True)
def _busy() -> Iterator[None]:
    stop = Event()
    threads = [Thread(target=_spin, args=(stop,), daemon=True) for _ in range(3)]
    for thread in threads:
        thread.start()
    yield
    stop.set()
    for thread in threads:
        thread.join(30.0)
        assert not thread.is_alive()


@pytest.fixture(autouse=True)
def _settle_steps() -> Iterator[None]:
    yield
    with room.engine._RUNNING_LOCK:
        threads = tuple(room.engine._RUNNING.values())
    for thread in threads:
        thread.join(10.0)
        assert not thread.is_alive()


@pytest.mark.parametrize("turn", range(60))
def test_turn(turn: int) -> None:
    TESTS[turn % len(TESTS)]()
