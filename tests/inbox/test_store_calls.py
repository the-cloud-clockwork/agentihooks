import time
from contextvars import copy_context
from threading import Thread

import pytest

from scripts.inbox import store_calls

pytestmark = pytest.mark.unit

WAIT_S = 0.02


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_request_adds_its_wait_to_the_open_count_and_every_count_around_it() -> None:
    outer = store_calls.Count()
    inner = store_calls.Count(outer)
    with store_calls.into(outer), store_calls.request():
        pass
    with store_calls.into(inner), store_calls.request():
        time.sleep(WAIT_S)
    assert (inner.calls, outer.calls) == (1, 2)
    assert WAIT_S <= inner.seconds <= outer.seconds < 1.0


@pytest.mark.feature("swarm-tick-store-calls")
def test_the_count_open_before_a_block_is_open_again_after_it_failed() -> None:
    outer, inner = store_calls.Count(), store_calls.Count()
    with store_calls.into(outer):
        with pytest.raises(ConnectionError), store_calls.into(inner), store_calls.request():
            raise ConnectionError
        assert store_calls.CURRENT.get() is outer
    assert store_calls.CURRENT.get() is None
    assert (inner.calls, outer.calls) == (1, 0)


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_request_with_no_open_count_runs_and_counts_nowhere() -> None:
    closed = store_calls.Count()
    with store_calls.into(closed):
        pass
    with store_calls.request():
        pass
    assert (closed.calls, closed.seconds) == (0, 0.0)


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_thread_given_the_context_adds_to_the_count_open_in_it() -> None:
    count = store_calls.Count()

    def ask() -> None:
        with store_calls.request():
            pass

    with store_calls.into(count):
        threads = [Thread(target=copy_context().run, args=(ask,)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert count.calls == 8


@pytest.mark.feature("hub-admission-request-counts")
def test_only_the_requests_of_the_thread_that_opened_the_count_are_in_a_row() -> None:
    def ask() -> int:
        with store_calls.request():
            time.sleep(WAIT_S)
        found = store_calls.CURRENT.get()
        assert found is not None
        if found.calls == 1:
            other = Thread(target=copy_context().run, args=(ask,))
            other.start()
            other.join()
            assert (found.calls, found.in_row) == (2, 1)
            assert WAIT_S <= found.in_row_s < found.seconds
        return found.calls

    around = store_calls.Count()
    with store_calls.into(around):
        assert store_calls.counted(ask)() == 2
        assert store_calls.CURRENT.get() is around
    assert (around.calls, around.in_row) == (2, 1)
