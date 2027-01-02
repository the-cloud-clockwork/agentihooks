import gc
import weakref
from collections.abc import Callable
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from scripts.events import scope
from scripts.events.bus import Consumer, Delivery, EventLog

pytestmark = pytest.mark.unit


class Log:
    def __init__(self, pull: Callable[[int, int], list[Delivery]]) -> None:
        self.pull = pull

    def consumer(self, *_: object) -> Consumer:
        return cast(Consumer, SimpleNamespace(fetch=self.pull, ready=self.pull))


def reader(logs: list[Log]) -> scope.MergedConsumer:
    return scope.MergedConsumer(lambda: cast(list[EventLog], logs), "durable", "swarm.>", None)


@pytest.mark.feature("event-fetch-visits-every-log")
def test_a_ready_bound_log_is_read_after_an_empty_pull_spends_the_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(scope, "monotonic", lambda: clock.now)
    acknowledgement = Mock()
    ready = cast(Delivery, SimpleNamespace(ack=acknowledgement))
    calls: list[str] = []

    def empty(batch: int, timeout_ms: int) -> list[Delivery]:
        calls.append("empty")
        clock.now += 0.021
        return []

    def waiting(batch: int, timeout_ms: int) -> list[Delivery]:
        calls.append("ready")
        return [ready]

    consumer = reader([Log(empty), Log(waiting)])
    assert consumer.fetch(0, 0) == []
    deliveries = consumer.fetch(2, 20)
    assert deliveries == [ready]
    assert calls == ["empty", "ready"]
    deliveries[0].ack()
    acknowledgement.assert_called_once_with()


@pytest.mark.feature("event-fetch-visits-every-log")
def test_empty_logs_share_the_round_wait_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(scope, "monotonic", lambda: clock.now)
    waits: list[int] = []

    def empty(batch: int, timeout_ms: int) -> list[Delivery]:
        waits.append(timeout_ms)
        clock.now += timeout_ms / 1000
        return []

    consumer = reader([Log(empty) for _ in range(5)])
    assert consumer.fetch(3, 100) == []
    assert clock.now <= 0.1
    assert sum(waits) <= 100


@pytest.mark.feature("event-fetch-visits-every-log")
def test_log_order_and_acknowledgements_survive_batch_rotation() -> None:
    acknowledgements = [Mock() for _ in range(4)]
    items = [cast(Delivery, SimpleNamespace(ack=ack)) for ack in acknowledgements]

    def pull(messages: list[Delivery], batch: int, timeout_ms: int) -> list[Delivery]:
        taken = messages[:batch]
        del messages[:batch]
        return taken

    first, second = items[:2], items[2:]
    consumer = reader([Log(lambda b, t: pull(first, b, t)), Log(lambda b, t: pull(second, b, t))])
    assert consumer.fetch(1, 100) == items[:1]
    assert consumer.fetch(2, 100) == items[2:]
    assert consumer.fetch(2, 100) == items[1:2]
    for delivery in items:
        delivery.ack()
    for ack in acknowledgements:
        ack.assert_called_once_with()
    assert consumer.fetch(2, 20) == []


@pytest.mark.feature("event-fetch-visits-every-log")
def test_a_removed_log_is_held_until_the_next_round_so_no_new_log_takes_its_address() -> None:
    fresh = cast(Delivery, object())
    logs = [Log(lambda batch, timeout_ms: [])]
    consumer = reader(logs)
    assert consumer.fetch(1, 20) == []
    removed = weakref.ref(logs.pop())
    gc.collect()
    assert removed() is not None
    logs.append(Log(lambda batch, timeout_ms: [fresh]))
    assert consumer.fetch(1, 20) == [fresh]
    gc.collect()
    assert removed() is None


@pytest.mark.feature("event-fetch-visits-every-log")
def test_fresh_check_is_registered_and_refuses_a_lost_ready_visit(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import event_fetch_visits_every_log
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["event-fetch-visits-every-log"] is event_fetch_visits_every_log.holds
    assert event_fetch_visits_every_log.holds()
    monkeypatch.setattr(scope.MergedConsumer, "fetch", lambda *_: [])
    assert not event_fetch_visits_every_log.holds()


@pytest.mark.feature("event-fetch-visits-every-log")
@pytest.mark.wall_clock
def test_all_bound_pulls_start_before_one_shared_wait_and_keep_late_deliveries() -> None:
    import time
    from concurrent.futures import Future

    started: list[Future[list[Delivery]]] = []

    class Silent:
        def start_ready(self, batch: int, timeout_ms: int) -> Future[list[Delivery]]:
            pending: Future[list[Delivery]] = Future()
            started.append(pending)
            return pending

    logs = cast(list[EventLog], [SimpleNamespace(consumer=lambda *_: Silent()) for _ in range(50)])
    consumer = scope.MergedConsumer(lambda: logs, "shared-round", "swarm.>", None)
    consumer.fetch(0, 0)
    began = time.monotonic()
    assert consumer.fetch(1, 20) == []
    assert time.monotonic() - began < 0.1
    assert len(started) == 50
    first, second = cast(Delivery, object()), cast(Delivery, object())
    started[0].set_result([first])
    started[1].set_result([second])
    assert consumer.fetch(1, 20) == [first]
    assert consumer.fetch(1, 20) == [second]
