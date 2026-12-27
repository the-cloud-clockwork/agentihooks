import asyncio
import threading
import time
from collections.abc import Coroutine, Iterator
from concurrent.futures import Future
from typing import Any, cast
from unittest.mock import Mock

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import memory, nats
from scripts.events.bus import Bus, Envelope
from scripts.events.config import BusConfig
from scripts.inbox import bus
from scripts.inbox.record_store import as_redis
from scripts.inbox.store import InboxStore
from scripts.storage.errors import StoreGone, StoreSilent


async def _never_finishes(cancelled: threading.Event) -> None:
    try:
        await asyncio.Event().wait()
    finally:
        cancelled.set()


@pytest.fixture
def stalled_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[nats._Loop, list[Future[Any]], threading.Event]]:
    loop = nats._Loop()
    futures: list[Future[Any]] = []
    cancelled = threading.Event()
    submit = asyncio.run_coroutine_threadsafe

    def capture(coro: Coroutine[Any, Any, Any], target: asyncio.AbstractEventLoop) -> Future[Any]:
        future = submit(coro, target)
        futures.append(future)
        return future

    def rescue() -> None:
        for future in futures:
            future.cancel()

    monkeypatch.setattr(nats, "LOOP_RUN_S", 0.05, raising=False)
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", capture)
    timer = threading.Timer(10, rescue)
    timer.start()
    try:
        yield loop, futures, cancelled
    finally:
        timer.cancel()
        rescue()
        loop.run(asyncio.sleep(0))
        loop.close()
        timer.join(10)


@pytest.mark.feature("nats-loop-timeout")
def test_the_default_runner_bound_preserves_ten_second_requests() -> None:
    assert 10 < getattr(nats, "LOOP_RUN_S", float("inf")) <= 30


@pytest.mark.feature("nats-loop-timeout")
def test_an_expired_future_is_bounded_cancelled_and_reraised(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = nats._Loop()
    error = TimeoutError("expired")
    future = Mock(spec=Future)
    future.result.side_effect = error
    submit = Mock(return_value=future)
    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", submit)
    coro = asyncio.sleep(0)
    try:
        with pytest.raises(TimeoutError) as raised:
            loop.run(coro)
        assert raised.value is error
        submit.assert_called_once_with(coro, loop._loop)
        future.result.assert_called_once_with(timeout=nats.LOOP_RUN_S)
        future.cancel.assert_called_once_with()
    finally:
        coro.close()
        loop.close()


@pytest.mark.feature("nats-loop-timeout")
@pytest.mark.wall_clock
def test_a_never_completing_coroutine_times_out_and_is_cancelled(
    stalled_loop: tuple[nats._Loop, list[Future[Any]], threading.Event],
) -> None:
    loop, futures, cancelled = stalled_loop
    started = time.monotonic()
    with pytest.raises(TimeoutError, match=r"_never_finishes had no end after \d+\.\d s") as raised:
        loop.run(_never_finishes(cancelled))
    assert type(raised.value).__name__ == "TimeoutError"
    assert time.monotonic() - started < 5
    assert futures[0].cancelled()
    assert cancelled.wait(10)
    assert loop.run(asyncio.sleep(0, result="ready")) == "ready"


@pytest.mark.feature("nats-loop-timeout")
@pytest.mark.wall_clock
def test_calls_under_one_deadline_share_it_and_a_call_past_it_is_not_sent(
    monkeypatch: pytest.MonkeyPatch, stalled_loop: tuple[nats._Loop, list[Future[Any]], threading.Event]
) -> None:
    from scripts.events.bus import calls_within

    loop, futures, cancelled = stalled_loop
    monkeypatch.setattr(nats, "LOOP_RUN_S", 30)
    started = time.monotonic()
    with calls_within(1):
        assert loop.run(asyncio.sleep(0, result="ready")) == "ready"
        with pytest.raises(TimeoutError), calls_within(30):
            loop.run(_never_finishes(cancelled))
        late = _never_finishes(cancelled)
        with pytest.raises(TimeoutError, match="deadline the calls share passed before _never_finishes"):
            loop.run(late)
    assert time.monotonic() - started < 5
    assert len(futures) == 2
    assert late.cr_frame is None
    assert loop.run(asyncio.sleep(0, result="unbounded again")) == "unbounded again"


@pytest.mark.feature("nats-loop-timeout")
def test_healthy_results_and_coroutine_errors_still_reach_the_caller() -> None:
    loop = nats._Loop()

    async def fail() -> None:
        raise LookupError("original error")

    try:
        assert loop.run(asyncio.sleep(0, result="result")) == "result"
        with pytest.raises(LookupError, match="^original error$"):
            loop.run(fail())
    finally:
        loop.close()


@pytest.mark.feature("nats-loop-timeout")
@pytest.mark.wall_clock
def test_a_store_call_past_the_bound_is_a_silent_store_that_names_the_call_and_its_seconds(
    stalled_loop: tuple[nats._Loop, list[Future[Any]], threading.Event],
) -> None:
    loop, _, cancelled = stalled_loop
    words = r"nats timed out: _never_finishes had no end after \d+\.\d s"
    with pytest.raises(StoreSilent, match=words) as raised, as_redis():
        loop.run(_never_finishes(cancelled))
    assert "unreachable" not in str(raised.value)


@pytest.mark.feature("nats-loop-timeout")
def test_a_timeout_a_call_raises_itself_keeps_its_kind_and_stays_an_unreachable_store() -> None:
    loop = nats._Loop()

    async def unanswered() -> None:
        raise BusTimeout

    async def late() -> None:
        raise TimeoutError("the server did not finish the connect handshake")

    try:
        with pytest.raises(BusTimeout):
            loop.run(unanswered())
        with pytest.raises(StoreGone, match="nats is unreachable: the server did not finish") as raised, as_redis():
            loop.run(late())
        assert type(raised.value.__cause__) is TimeoutError
    finally:
        loop.close()


@pytest.mark.feature("nats-loop-timeout")
@pytest.mark.wall_clock
def test_an_inbox_send_returns_with_redis_delivery_deferred_after_runner_timeout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stalled_loop: tuple[nats._Loop, list[Future[Any]], threading.Event],
) -> None:
    from tests.store_double import StoreDouble

    loop, futures, cancelled = stalled_loop
    for key, value in {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_SCOPED": "1",
        "AGENTIHOOKS_BUS_SWARMS": "swarm",
        "AGENTIHOOKS_HIVE_ID": "member",
        "AGENTIHOOKS_HIVE_REDIS_URL": "redis://member",
        "AGENTIHOOKS_DEPLOYMENT": "remote",
    }.items():
        monkeypatch.setenv(key, value)
    shared = cast(Bus, memory.open_bus(BusConfig(scoped=True)))
    publisher = bus.SeatPublisher(lambda: shared)
    monkeypatch.setattr(bus, "OPEN_WAIT_S", 30.0)
    monkeypatch.setattr(bus, "_publisher", lambda config: publisher)

    def publish(subject: str, event: Envelope) -> None:
        loop.run(_never_finishes(cancelled))

    monkeypatch.setattr(shared.for_swarm("swarm").events, "publish", publish)
    store = InboxStore(StoreDouble())
    started = time.monotonic()
    try:
        item = store.send("alice", "eng-1@swarm", "work")
        assert time.monotonic() - started < 5
        assert store.get(item.id) == item
        assert item.state == "pending"
        assert publisher._bus is None
        assert "the Redis recheck delivers it" in capsys.readouterr().err
        assert futures[0].cancelled()
        assert cancelled.wait(10)
    finally:
        shared.close()
