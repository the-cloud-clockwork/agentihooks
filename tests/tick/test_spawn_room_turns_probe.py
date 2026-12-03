"""Probe, diffcheck only: the site edge and drop tests as alternating pytest items on one worker under GIL load."""

from collections.abc import Iterator
from threading import Event, Thread

import pytest

from tests.tick import test_spawn_room as room

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("spawn-room-turns")]

SPINNERS = 3


def _spin(stop: Event) -> None:
    while not stop.is_set():
        sum(range(1000))


@pytest.fixture(scope="module", autouse=True)
def _busy() -> Iterator[None]:
    stop = Event()
    threads = [Thread(target=_spin, args=(stop,), daemon=True) for _ in range(SPINNERS)]
    for thread in threads:
        thread.start()
    yield
    stop.set()
    for thread in threads:
        thread.join(30.0)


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
    if turn % 2:
        room.test_a_step_spawn_does_not_need_is_dropped_after_a_need_the_reserve_cut()
    else:
        room.test_the_reserve_reaches_a_slow_step_of_an_earlier_site_through_its_site_edge()
