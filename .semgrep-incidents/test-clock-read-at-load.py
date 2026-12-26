import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from time import monotonic

import pytest

# ruleid: test-clock-read-at-load
NOW = int(time.time() * 1000)
# ruleid: test-clock-read-at-load
SEEN = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
# ruleid: test-clock-read-at-load
STARTED = monotonic()
# ruleid: test-clock-read-at-load
LEASE = {"task": "t1", "deadline": time.time() + 600}
# ruleid: test-clock-read-at-load
STAMP = time.strftime("%H:%M")

ROW_AT = 90_000_000
# ok: test-clock-read-at-load
SHOWN = time.strftime("%H:%M", time.localtime(ROW_AT / 1000))
# ok: test-clock-read-at-load
FIXED = datetime(2026, 12, 26, tzinfo=timezone.utc)
# ok: test-clock-read-at-load
CLOCK: Callable[[], float] = lambda: time.time()


class Lease:
    # ruleid: test-clock-read-at-load
    day = date.today()

    def __init__(self) -> None:
        # ok: test-clock-read-at-load
        self.ends = time.time() + 60

    def left(self) -> float:
        # ok: test-clock-read-at-load
        return self.ends - time.time()


# ruleid: test-clock-read-at-load
def held(at: float = time.time()) -> float:
    return at


# ruleid: test-clock-read-at-load
@pytest.mark.parametrize("at", [time.time(), 0.0])
def test_a_time_given_to_a_decorator(at: float) -> None:
    assert held(at) == at


# ruleid: test-clock-read-at-load
@pytest.mark.parametrize(argnames="at", argvalues=[time.time()])
def test_a_time_given_to_a_decorator_by_keyword(at: float) -> None:
    assert held(at) == at


# ok: test-clock-read-at-load
@pytest.mark.parametrize("clock", [lambda: time.time(), time.monotonic])
def test_a_time_read_inside_its_own_function(clock: Callable[[], float]) -> None:
    # ok: test-clock-read-at-load
    now = time.time()

    # ok: test-clock-read-at-load
    def later(at: float = time.time()) -> float:
        return at + clock()

    assert later() >= now


async def test_a_time_read_inside_an_async_function() -> None:
    # ok: test-clock-read-at-load
    assert datetime.now(timezone.utc) > FIXED
