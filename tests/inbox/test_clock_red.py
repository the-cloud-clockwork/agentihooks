"""The new clock check against the fixture as dev has it; lives only on a proof branch."""

import time
from collections.abc import Callable

from tests.inbox.test_dispatch import clock  # noqa: F401


def test_the_clock_moves_only_when_a_test_moves_it(clock: Callable[[float], None]) -> None:  # noqa: F811
    started = time.time()
    time.sleep(0.01)
    assert time.time() == started
    clock(10)
    assert time.time() == started + 10
