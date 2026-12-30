import asyncio
import threading
import time
from collections.abc import Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from itertools import islice
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from nats import errors as nats_errors
from nats.js import api
from nats.js.errors import APIError, BucketNotFoundError, NotFoundError

from scripts.events import factory, nats
from scripts.events.bus import Bus, Consumer, Delivery, EventLog, StateConflict, StateStore, WorkQueue
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope

from . import nats_server

pytestmark = pytest.mark.unit

POLICY = QueuePolicy(max_deliver=3, ack_wait_ms=1_000, backoff_ms=(200, 400, 800))
LOG_POLICY = QueuePolicy(max_deliver=3, ack_wait_ms=1_000)
IDLE_POLICY = replace(LOG_POLICY, inactive_ms=60_000)


def event(event_id: str = "e1") -> Envelope:
    return Envelope(
        id=event_id, type="task.claimed", swarm="s", entity="task", key="t1", version=1, time=0, author="a", data={}
    )


@pytest.fixture
def url(tmp_path):
    with nats_server.running(tmp_path / "jetstream") as running:
        yield running


@pytest.fixture
def bus(url):
    opened = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY))
    yield opened
    opened.close()


def _consumer_config(bus, stream: str, durable: str):
    return bus._loop.run(bus._js.consumer_info(stream, durable)).config


def test_the_loop_runs_every_coroutine_on_one_private_thread():
    loop = nats._Loop()

    async def where():
        return threading.current_thread()

    first, second = loop.run(where()), loop.run(where())
    loop.close()
    assert first is second is loop.thread
    assert first is not threading.current_thread()
    assert first.name == "agentihooks-nats-bus"
    assert first.daemon is True
    assert not first.is_alive()


def test_the_loop_raises_the_coroutine_error_in_the_caller():
    loop = nats._Loop()

    async def fail():
        raise LookupError("boom")

    with pytest.raises(LookupError, match="^boom$"):
        loop.run(fail())
    loop.close()


def test_the_loop_refuses_work_once_closed():
    loop = nats._Loop()
    loop.close()
    coro = asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="^bus is closed$"):
        loop.run(coro)
    loop.close()


def test_the_factory_opens_the_nats_backend(url):
    opened = factory.open_bus(BusConfig(backend="nats", url=url))
    try:
        assert isinstance(opened, nats.NatsBus)
        assert isinstance(opened, Bus)
    finally:
        opened.close()


def test_open_bus_defaults_to_the_local_server_url(monkeypatch):
    seen = []
    monkeypatch.setattr(nats.NatsBus, "__init__", lambda self, config, url: seen.append(url))
    nats.open_bus(BusConfig(backend="nats"))
    assert seen == ["nats://127.0.0.1:4222"]


def test_every_part_satisfies_its_bus_protocol(bus):
    assert isinstance(bus.events, EventLog)
    assert isinstance(bus.events.consumer("d", "swarm.>"), Consumer)
    queue = bus.queue("work", POLICY)
    assert isinstance(queue, WorkQueue)
    queue.offer(event())
    assert isinstance(queue.take(500), Delivery)
    assert isinstance(bus.state("tasks"), StateStore)


def test_the_event_log_and_queue_create_only_pull_consumers(bus):
    bus.events.consumer("watcher", "swarm.>")
    bus.queue("work", POLICY)
    log = _consumer_config(bus, nats.EVENT_STREAM, "watcher")
    work = _consumer_config(bus, nats.queue_stream("work"), "work")
    assert (log.deliver_subject, work.deliver_subject) == (None, None)
    assert log.filter_subjects == ["swarm.>", "legacy.swarm.>"]
    assert work.filter_subject == "agentihooks.queue.work"


def test_a_consumer_carries_the_queue_policy(bus):
    bus.events.consumer("watcher", "swarm.>")
    bus.queue("work", POLICY)
    log = _consumer_config(bus, nats.EVENT_STREAM, "watcher")
    work = _consumer_config(bus, nats.queue_stream("work"), "work")
    assert (log.max_deliver, log.ack_wait, log.backoff) == (-1, 1.0, None)
    assert (work.max_deliver, work.backoff) == (-1, [0.2, 0.4])


@pytest.mark.feature("swarm-review-trigger")
def test_an_event_log_consumer_reports_its_durable_creation_time(bus: nats.NatsBus, url: str) -> None:
    first = bus.events.consumer("watcher", "swarm.>")
    info = bus._loop.run(bus._js.consumer_info(nats.EVENT_STREAM, "watcher"))
    assert first.created == int(info.created.timestamp() * 1000)
    rebound = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY))
    try:
        assert rebound.events.consumer("watcher", "swarm.>").created == first.created
    finally:
        rebound.close()


@pytest.mark.feature("events-consumer-one-pull-subscription")
def test_a_repeat_event_log_consumer_reuses_its_one_pull_subscription(bus: nats.NatsBus) -> None:
    first = bus.events.consumer("watcher", "swarm.>")
    bound = len(bus._nc._subs)
    again = [bus.events.consumer("watcher", "swarm.>") for _ in range(3)]
    assert len(bus._nc._subs) == bound
    assert all(consumer is first for consumer in again)


@pytest.mark.feature("events-consumer-one-pull-subscription")
def test_an_event_log_rebinds_after_its_durable_is_deleted(bus: nats.NatsBus) -> None:
    durable, subject = "review.consumer", "swarm.>"
    first = bus.events.consumer(durable, subject)
    bus.events.publish("swarm.s.task.claimed", event("before"))
    [delivery] = first.fetch(1, 500)
    delivery.ack()
    bound = len(bus._nc._subs)
    assert isinstance(first, nats.NatsConsumer)
    subscription = first._subscription
    bus._loop.run(bus._js.delete_consumer(nats.EVENT_STREAM, nats.consumer_name(durable)))
    with pytest.raises(APIError):
        first.fetch(1, 100)
    rebound = bus.events.consumer(durable, subject)
    assert rebound is first
    assert first._subscription is subscription
    bus.events.publish("swarm.s.task.claimed", event("after"))
    deliveries = rebound.fetch(10, 500)
    assert "after" in [delivery.event.id for delivery in deliveries]
    assert len(bus._nc._subs) == bound


@pytest.mark.feature("events-consumer-one-pull-subscription")
def test_an_empty_event_log_fetch_keeps_its_cached_binding(bus: nats.NatsBus) -> None:
    first = bus.events.consumer("review.consumer", "swarm.>")
    bound = len(bus._nc._subs)
    assert first.fetch(1, 50) == []
    assert bus.events.consumer("review.consumer", "swarm.>") is first
    assert len(bus._nc._subs) == bound


@pytest.mark.feature("events-consumer-expiry-reuse")
def test_an_expired_cached_event_consumer_recovers_with_one_pull_subscription(bus: nats.NatsBus) -> None:
    policy = QueuePolicy(max_deliver=3, ack_wait_ms=1_000, inactive_ms=500)
    first = bus.events.consumer("idle", "swarm.>", policy)
    original_created = first.created
    bound = len(bus._nc._subs)
    deadline = time.monotonic() + 15
    while "idle" in nats_server.durables(bus) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert "idle" not in nats_server.durables(bus)

    recovered = bus.events.consumer("idle", "swarm.>", policy)
    info = bus._loop.run(bus._js.consumer_info(nats.EVENT_STREAM, "idle"))
    assert recovered.created == int(info.created.timestamp() * 1000)
    assert recovered.created != original_created
    bus.events.publish("swarm.s.task", event("after-expiry"))
    assert [delivery.event.id for delivery in recovered.fetch(1, 1_000)] == ["after-expiry"]
    assert recovered is first
    assert len(bus._nc._subs) == bound


@pytest.mark.feature("events-consumer-expiry-reuse")
def test_concurrent_first_event_consumer_calls_bind_one_pull_subscription(
    bus: nats.NatsBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound = len(bus._nc._subs)
    barrier = threading.Barrier(2)
    original = bus._loop.run

    def run(coroutine: Coroutine[Any, Any, Any]) -> Any:
        try:
            barrier.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        return original(coroutine)

    monkeypatch.setattr(bus._loop, "run", run)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first_call = executor.submit(bus.events.consumer, "racing", "swarm.>")
        second_call = executor.submit(bus.events.consumer, "racing", "swarm.>")
        first, second = first_call.result(timeout=30), second_call.result(timeout=30)
    assert first is second
    assert len(bus._nc._subs) == bound + 1


@pytest.mark.feature("swarm-review-trigger")
def test_a_consumer_reports_no_created_time_until_its_durable_creation_is_set() -> None:
    consumer = nats.NatsConsumer(mock.Mock(), mock.Mock(), mock.Mock(), LOG_POLICY, "queue.work")
    assert consumer.created is None


def test_a_durable_without_an_inactive_threshold_stays_and_one_with_it_is_reaped_once_idle(bus):
    bus.events.consumer("kept", "swarm.>", LOG_POLICY)
    bus.events.consumer("idle", "swarm.>", QueuePolicy(max_deliver=3, ack_wait_ms=1_000, inactive_ms=500))
    assert _consumer_config(bus, nats.EVENT_STREAM, "kept").inactive_threshold is None
    assert _consumer_config(bus, nats.EVENT_STREAM, "idle").inactive_threshold == 0.5
    deadline = time.monotonic() + 15
    while "idle" in nats_server.durables(bus) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert nats_server.durables(bus) == ["kept"]


def test_a_durable_consumer_refuses_another_filter(bus):
    bus.events.consumer("watcher", "swarm.a.>")
    with pytest.raises(ValueError, match=r"^durable consumer 'watcher' filters 'swarm.a.>', not 'swarm.b.>'$"):
        bus.events.consumer("watcher", "swarm.b.>")


def test_a_work_queue_refuses_another_policy(bus):
    bus.queue("work", POLICY)
    assert bus.queue("work", POLICY) is bus.queue("work", POLICY)
    with pytest.raises(ValueError, match=r"^work queue 'work' already has another policy$"):
        bus.queue("work", QueuePolicy())


def test_a_bind_bus_creates_nothing_and_binds_what_another_bus_created(url):
    binder = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY, provision=False))
    try:
        assert binder._loop.run(binder._js.streams_info()) == []
        with pytest.raises(nats.NotFoundError):
            binder.queue("work", POLICY)
        with pytest.raises(BucketNotFoundError):
            binder.state("tasks")
        with pytest.raises(nats.NotFoundError):
            binder.events.consumer("watcher", "swarm.>")
        assert binder._loop.run(binder._js.streams_info()) == []
        owner = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY))
        try:
            owner.queue("work", POLICY).offer(event("w1"))
            owner.state("tasks").create("k", b"v")
            owner.events.consumer("watcher", "swarm.>")
            owner.events.publish("swarm.s.task.claimed", event("l1"))
            for log, subject in ((binder.events, "swarm.>"), (binder.dead, "dead.>")):
                with pytest.raises(nats.NotFoundError):
                    log.consumer("unmade", subject)
            assert [c.name for c in owner._loop.run(owner._js.consumers_info(nats.EVENT_STREAM))] == ["watcher"]
            assert owner._loop.run(owner._js.consumers_info(nats.DEAD_STREAM)) == []
            with pytest.raises(ValueError, match=r"^durable consumer 'watcher' filters 'swarm.>', not 'swarm.s.>'$"):
                binder.events.consumer("watcher", "swarm.s.>")
            assert [d.event.id for d in binder.events.consumer("watcher", "swarm.>").fetch(1, 500)] == ["l1"]
            assert binder.queue("work", POLICY).take(500).event.id == "w1"
            assert binder.state("tasks").get("k").value == b"v"
            assert _consumer_config(binder, nats.queue_stream("work"), "work").backoff == [0.2, 0.4]
        finally:
            owner.close()
    finally:
        binder.close()


def test_a_delivery_reports_its_event_and_attempt(bus):
    queue = bus.queue("work", POLICY)
    queue.offer(event("e7"))
    delivery = queue.take(500)
    assert (delivery.event, delivery.attempt) == (event("e7"), 1)
    delivery.term()
    assert queue.take(1_000) is None


def test_the_facade_serves_calls_from_many_caller_threads(bus):
    queue = bus.queue("work", POLICY)
    offered = []
    threads = [threading.Thread(target=lambda i=i: offered.append(queue.offer(event(f"e{i}")))) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert offered == [True] * 8
    taken = {queue.take(500).event.id for _ in range(8)}
    assert taken == {f"e{i}" for i in range(8)}


def test_watch_runs_its_body_on_the_caller_thread(bus):
    store = bus.state("tasks")
    store.create("k", b"v1")
    threads = [threading.current_thread() for _ in islice(store.watch("k"), 2)]
    assert threads == [threading.current_thread()]
    assert bus._loop.thread not in threads


def test_close_stops_the_loop_thread_and_refuses_later_calls(url):
    opened = nats.open_bus(BusConfig(backend="nats", url=url))
    opened.close()
    assert not opened._loop.thread.is_alive()
    with pytest.raises(RuntimeError, match="^bus is closed$"):
        opened.events.publish("swarm.s.task", event())


def test_a_new_loop_starts_open():
    loop = nats._Loop()
    assert loop.closed is False
    loop.close()
    assert loop.closed is True


class _Idle:
    def __init__(self, *args, **kwargs):
        self.started = False

    def start(self):
        self.started = True

    def join(self, timeout):
        pass

    def is_alive(self):
        return False


class _Unset:
    timeouts = []

    def set(self):
        pass

    def wait(self, timeout):
        self.timeouts.append(timeout)
        return False


class _Stuck:
    def __init__(self):
        self.timeouts = []

    def join(self, timeout):
        self.timeouts.append(timeout)

    def is_alive(self):
        return True


def test_a_loop_that_never_runs_is_refused_at_its_start_bound(monkeypatch):
    monkeypatch.setattr(_Unset, "timeouts", [])
    monkeypatch.setattr(nats.threading, "Thread", _Idle)
    monkeypatch.setattr(nats.threading, "Event", _Unset)
    with pytest.raises(RuntimeError, match="^bus loop did not start$"):
        nats._Loop()
    assert _Unset.timeouts == [nats.LOOP_START_S]


class _Late(_Unset):
    def wait(self, timeout):
        time.sleep(0.2)
        return super().wait(timeout)


def test_a_running_loop_that_misses_its_start_bound_is_stopped_and_closed(monkeypatch):
    monkeypatch.setattr(_Unset, "timeouts", [])
    threads = []

    def record(*args, **kwargs):
        threads.append(threading.Thread(*args, **kwargs))
        return threads[-1]

    monkeypatch.setattr(nats, "threading", SimpleNamespace(Thread=record, Event=_Late))
    with pytest.raises(RuntimeError, match="^bus loop did not start$"):
        nats._Loop()
    threads[0].join(5)
    assert not threads[0].is_alive()


def test_a_loop_that_never_stops_is_refused_at_its_stop_bound():
    loop = nats._Loop()
    thread, stuck = loop.thread, _Stuck()
    loop.thread = stuck
    with pytest.raises(RuntimeError, match="^bus loop did not stop$"):
        loop.close()
    assert stuck.timeouts == [nats.LOOP_STOP_S]
    thread.join(5)
    assert not thread.is_alive()
    loop._loop.close()


def test_the_consumer_config_asks_for_explicit_acks():
    config = nats._consumer_config("d", "swarm.>", POLICY)
    assert (config.durable_name, config.filter_subject) == ("d", "swarm.>")
    assert config.ack_policy == api.AckPolicy.EXPLICIT
    assert (config.max_deliver, config.ack_wait, config.backoff) == (-1, 1.0, [0.2, 0.4])


def test_a_work_queue_stream_keeps_work_queue_retention(bus):
    bus.queue("work", POLICY)
    info = bus._loop.run(bus._js.stream_info(nats.queue_stream("work")))
    assert info.config.retention == api.RetentionPolicy.WORK_QUEUE


def test_queue_names_have_stable_bounded_nats_stream_identifiers():
    assert nats.queue_stream("work") == "AGENTIHOOKS-QUEUE-work"
    assert nats.queue_stream("Work-9-a") == "AGENTIHOOKS-QUEUE-Work-9-a"
    assert nats.queue_stream("Work_9-a") != nats.queue_stream("Work-9-a")
    assert nats.queue_stream("swarm.rig.ready.eng") == (
        "AGENTIHOOKS-QUEUE-hca99d3a2340278a9654e1cae8e2a90ce639c9f79f5d643206ccde38b8a0fd396"
    )
    assert nats.queue_stream("swarm-rig-ready-eng") != nats.queue_stream("swarm.rig.ready.eng")
    assert len(nats.queue_stream("x" * 1000)) == 83
    assert nats.queue_stream("ca99d3a2340278a9654e1cae8e2a90ce639c9f79f5d643206ccde38b8a0fd396") != (
        nats.queue_stream("swarm.rig.ready.eng")
    )


def test_a_readiness_subject_can_name_a_real_nats_work_queue(bus):
    queue = bus.queue("swarm.rig.ready.eng", POLICY)
    offered = event("ready")
    assert queue.offer(offered) is True
    delivery = queue.take(500)
    assert delivery.event == offered
    assert delivery.attempt == 1
    delivery.ack()
    assert queue.take(10) is None


def test_new_consumer_names_accept_dotted_logical_names(bus):
    from scripts.events.subjects import consumer_name

    reader = bus.events.consumer("hub.task_ready", "swarm.>")
    assert bus.events.publish("swarm.s.task.ready", event("dotted"))
    delivery = reader.fetch(1, 500)[0]
    assert delivery.event.id == "dotted"
    delivery.ack()
    configured = _consumer_config(bus, nats.EVENT_STREAM, consumer_name("hub.task_ready"))
    assert "." not in configured.durable_name and "_" not in configured.durable_name


def test_existing_scoped_queue_messages_survive_new_name_generation(bus):
    from dataclasses import replace

    bus._config = replace(bus._config, scoped=True)
    from scripts.events.resource_names import legacy_stream_name

    legacy = legacy_stream_name("rig", "QUEUE_eng")
    bus._loop.run(
        bus._js.add_stream(name=legacy, subjects=["swarm.rig.queue.eng.>"], retention=api.RetentionPolicy.WORK_QUEUE)
    )
    offered = Envelope(
        id="retained", type="task.ready", swarm="rig", entity="task", key="one", version=1, time=0, author="a", data={}
    )
    bus._loop.run(bus._js.publish("swarm.rig.queue.eng.work", offered.encode(), stream=legacy))
    queue = bus.for_swarm("rig").queue("eng", POLICY)
    assert queue._stream == legacy
    delivery = queue.take(500)
    assert delivery.event == offered
    bus._loop.run(delivery._msg.ack_sync())
    assert bus._loop.run(bus._js.stream_info(legacy)).state.messages == 0


def test_existing_legacy_queue_and_consumer_keep_their_bindings(bus):
    from scripts.events.resource_names import legacy_queue_stream

    legacy = legacy_queue_stream("work_old")
    target = "agentihooks.queue.work_old"
    bus._loop.run(bus._js.add_stream(name=legacy, subjects=[target], retention=api.RetentionPolicy.WORK_QUEUE))
    bus._loop.run(bus._js.add_consumer(legacy, config=nats._consumer_config("work_old", target, POLICY)))
    bus._loop.run(bus._js.publish(target, event("retained").encode(), stream=legacy))
    queue = bus.queue("work_old", POLICY)
    assert queue._stream == legacy
    delivery = queue.take(500)
    assert delivery.event.id == "retained"
    delivery.ack()
    assert _consumer_config(bus, legacy, "work_old").durable_name == "work_old"


def test_new_scoped_streams_and_queues_use_hyphens(bus):
    from dataclasses import replace

    bus._config = replace(bus._config, scoped=True)
    from scripts.swarm.readiness import queue_name

    view = bus.for_swarm("rig")
    queue = view.queue(queue_name("rig", "eng"), POLICY)
    assert "." not in queue._stream and "_" not in queue._stream
    offered = Envelope(
        id="new", type="task.ready", swarm="rig", entity="task", key="one", version=1, time=0, author="a", data={}
    )
    assert queue.offer(offered)
    delivery = queue.take(500)
    assert delivery.event == offered
    delivery.ack()
    assert all(
        "." not in info.config.name and "_" not in info.config.name for info in bus._loop.run(bus._js.streams_info())
    )


def test_existing_event_and_dead_streams_survive_reopening(bus, url):
    bus._loop.run(bus._js.delete_stream(nats.EVENT_STREAM))
    bus._loop.run(bus._js.delete_stream("AGENTIHOOKS-DEAD"))
    bus._loop.run(nats.provision_events(bus._js, "AGENTIHOOKS_EVENTS", 120.0))
    bus._loop.run(bus._js.add_stream(name="AGENTIHOOKS_DEAD", subjects=["dead.>"]))
    assert bus._loop.run(
        bus._js.publish("legacy.swarm.s.task.ready", event("retained-log").encode(), stream="AGENTIHOOKS_EVENTS")
    )
    opened = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY))
    try:
        assert opened.events._stream == "AGENTIHOOKS_EVENTS"
        assert opened.dead._stream == "AGENTIHOOKS_DEAD"
        delivery = opened.events.consumer("reader", "swarm.>").fetch(1, 500)[0]
        assert delivery.event.id == "retained-log"
        delivery.ack()
    finally:
        opened.close()


def test_dead_letter_migration_reads_the_selected_legacy_stream(bus, url):
    bus._loop.run(bus._js.delete_stream("AGENTIHOOKS-DEAD"))
    bus._loop.run(bus._js.add_stream(name="AGENTIHOOKS_DEAD", subjects=["dead.>"]))
    letter = Envelope(
        id="old-letter",
        type="dead_lettered",
        swarm="rig",
        entity="task",
        key="one",
        version=1,
        time=0,
        author="a",
        data={},
    )
    bus._loop.run(bus._js.publish("dead.rig", letter.encode(), stream="AGENTIHOOKS_DEAD"))
    hub = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
    try:
        assert hub._legacy_dead._stream == "AGENTIHOOKS_DEAD"
        hub.migrate_dead("rig")
        [delivery] = hub.for_swarm("rig").dead.consumer("reader", "dead.>").fetch(1, 500)
        assert delivery.event == letter
        delivery.ack()
    finally:
        hub.close()


def test_a_bounded_first_connect_reconnects_without_end_once_connected(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = nats.Client()
    connect = mock.Mock(wraps=client.connect)
    monkeypatch.setattr(client, "connect", connect)
    monkeypatch.setattr(nats, "Client", mock.Mock(return_value=client))
    opened = nats.open_bus(BusConfig(backend="nats", url=url))
    options = dict(opened._nc.options)
    opened.close()
    lifecycle = connect.call_args.kwargs["disconnected_cb"].__self__
    assert (lifecycle.client, connect.call_args.kwargs["reconnected_cb"].__self__) == (opened._nc, lifecycle)
    connect.assert_called_once_with(
        url,
        disconnected_cb=lifecycle.disconnected,
        reconnected_cb=lifecycle.reconnected,
        allow_reconnect=False,
        max_reconnect_attempts=1,
        reconnect_time_wait=0,
        connect_timeout=nats.FIRST_CONNECT_S,
        error_cb=nats._unreported,
        name=nats.connection_name(),
    )
    assert (options["allow_reconnect"], options["max_reconnect_attempts"], options["reconnect_time_wait"]) == (
        True,
        -1,
        nats.RECONNECT_WAIT_S,
    )


def test_a_reconnecting_client_bounds_its_first_connect_and_a_first_connect_tries_twice_quickly():
    assert nats.connect_options(BusConfig(backend="nats", reconnect=True)) == {
        "allow_reconnect": True,
        "max_reconnect_attempts": 5,
        "name": nats.connection_name(),
    }
    assert nats.connect_options(BusConfig(backend="nats")) == {
        "allow_reconnect": False,
        "max_reconnect_attempts": 1,
        "reconnect_time_wait": 0,
        "connect_timeout": 2,
        "error_cb": nats._unreported,
        "name": nats.connection_name(),
    }
    assert nats.FIRST_CONNECT_S == 2


@pytest.mark.parametrize("error", [OSError("refused"), asyncio.TimeoutError(), nats_errors.NoServersError()], ids=str)
def test_a_connection_error_is_left_to_the_caller(caplog, error):
    caplog.set_level("DEBUG")
    assert asyncio.run(nats._unreported(error)) is None
    assert [record for record in caplog.records if record.name == "scripts.events.nats"] == []


def test_any_other_client_error_is_logged_in_one_line(caplog):
    caplog.set_level("DEBUG")
    error = nats_errors.AuthorizationError()
    asyncio.run(nats._unreported(error))
    assert [
        (record.name, record.levelname, record.msg, record.args, record.getMessage(), record.exc_info)
        for record in caplog.records
        if record.name == "scripts.events.nats"
    ] == [("scripts.events.nats", "ERROR", "%s", (error,), "nats: authorization failed", None)]


def test_an_unreachable_bus_raises_and_logs_no_connect_attempt(caplog):
    caplog.set_level("DEBUG")
    with pytest.raises(ConnectionError, match="answered the first connect within"):
        nats.open_bus(BusConfig(backend="nats", url=nats_server.closed_url()))
    assert [record.getMessage() for record in caplog.records if record.name.startswith("nats")] == []


@pytest.mark.feature("stack-starts-on-records")
def test_an_unreachable_bus_never_names_the_login_of_its_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats, "FIRST_CONNECT_RETRIES", 1)
    plain = nats_server.closed_url()
    with pytest.raises(ConnectionError) as raised:
        nats.open_bus(BusConfig(backend="nats", url=plain.replace("//", "//swarm:kept@")))
    assert str(raised.value) == f"nats: no server at {plain} answered the first connect within 1 retries"


@pytest.mark.wall_clock
def test_an_unreachable_bus_gives_up_within_seconds():
    started = time.monotonic()
    with pytest.raises(ConnectionError, match="answered the first connect within"):
        nats.open_bus(BusConfig(backend="nats", url=nats_server.closed_url()))
    assert time.monotonic() - started < nats.FIRST_CONNECT_S * 2


def test_a_reconnecting_bus_ends_its_first_connect_when_no_server_answers(monkeypatch):
    monkeypatch.setattr(nats, "FIRST_CONNECT_RETRIES", 1)
    url = f"nats://127.0.0.1:{nats_server.free_port()}"
    outcome: list[BaseException] = []

    def first_connect() -> None:
        try:
            nats.open_bus(BusConfig(backend="nats", url=url, reconnect=True))
        except BaseException as error:
            outcome.append(error)

    worker = threading.Thread(target=first_connect, daemon=True)
    worker.start()
    worker.join(timeout=60)
    assert not worker.is_alive()
    [error] = outcome
    assert isinstance(error, ConnectionError)
    assert str(error) == f"nats: no server at {url} answered the first connect within 1 retries"


@pytest.mark.feature("bus-connect-timeout-text")
def test_a_first_connect_that_never_finishes_its_handshake_names_the_server_and_its_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    monkeypatch.setattr(nats, "FIRST_CONNECT_S", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"nats://127.0.0.1:{silent.getsockname()[1]}"
        with pytest.raises(TimeoutError) as caught:
            nats.open_bus(BusConfig(backend="nats", url=url))
    assert str(caught.value) == f"nats: the server at {url} did not finish the connect handshake within 0.2 s"


def test_close_closes_the_server_connection(url):
    opened = nats.open_bus(BusConfig(backend="nats", url=url))
    connection = opened._nc
    opened.close()
    assert connection.is_closed


def test_close_stops_the_loop_when_the_connection_close_fails(url, monkeypatch):
    opened = nats.open_bus(BusConfig(backend="nats", url=url))
    connection = opened._nc

    async def refuse():
        raise OSError("connection close refused")

    monkeypatch.setattr(connection, "close", refuse)
    with pytest.raises(OSError, match="^connection close refused$"):
        opened.close()
    assert opened._loop.closed is True
    assert not opened._loop.thread.is_alive()


def test_the_event_log_refuses_a_subject_another_stream_owns(bus):
    bus.queue("work", POLICY)
    with pytest.raises(APIError):
        bus.events.publish("agentihooks.queue.work", event())


def test_an_offer_refuses_a_subject_another_stream_owns(bus):
    queue = bus.queue("work", POLICY)
    bus._loop.run(bus._js.delete_stream(nats.queue_stream("work")))
    bus._loop.run(bus._js.add_stream(name="OTHER", subjects=["agentihooks.queue.work"]))
    with pytest.raises(APIError):
        queue.offer(event())


def test_a_consumer_fetches_a_whole_batch(bus):
    consumer = bus.events.consumer("watcher", "swarm.>")
    for name in ("e1", "e2", "e3"):
        bus.events.publish("swarm.s.task", event(name))
    assert [d.event.id for d in consumer.fetch(2, 1_000)] == ["e1", "e2"]


def test_a_nak_without_a_delay_redelivers_at_once():
    seen = []

    async def nak(delay):
        seen.append(delay)

    msg = SimpleNamespace(data=event().encode(), metadata=SimpleNamespace(num_delivered=1), headers=None, nak=nak)
    loop = nats._Loop()
    try:
        nats.NatsDelivery(loop, msg).nak()
    finally:
        loop.close()
    assert seen == [0]


def test_a_dead_letter_is_published_before_the_original_is_terminated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    message = SimpleNamespace(data=event().encode(), metadata=SimpleNamespace(num_delivered=4), headers=None)

    async def terminate(terminated: object) -> None:
        assert terminated is message
        calls.append("term")

    async def publish(subject, data, *, stream, headers):
        letter = Envelope.decode(data)
        assert subject == f"dead.s.{letter.id}"
        assert stream == "AGENTIHOOKS-DEAD"
        assert headers == {"Nats-Msg-Id": letter.id, "Nats-Expected-Last-Subject-Sequence": "0"}
        assert letter.data == {"event": event().to_dict(), "source": "queue.work", "attempts": 3}
        assert letter.cause == event().id
        calls.append("publish")
        return SimpleNamespace(duplicate=False)

    monkeypatch.setattr(nats, "_term", terminate)
    subscription = SimpleNamespace(fetch=mock.AsyncMock(return_value=[message]))
    js = SimpleNamespace(
        _nc=SimpleNamespace(max_payload=1048576),
        stream_info=mock.AsyncMock(side_effect=NotFoundError()),
        publish=mock.AsyncMock(side_effect=OSError("dead stream unavailable")),
    )
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(loop, subscription, js, QueuePolicy(max_deliver=3), "queue.work")
        with pytest.raises(OSError, match="^dead stream unavailable$"):
            consumer.fetch(1, 100)
        assert calls == []
        js.publish = publish
        assert consumer.fetch(1, 100) == []
        assert calls == ["publish", "term"]
    finally:
        loop.close()


def test_old_restricted_credentials_dead_letter_without_metadata_discovery(monkeypatch):
    monkeypatch.setattr(nats.nkey, "parse_creds", lambda value: ("jwt", "key") if value == "old-creds" else None)
    monkeypatch.setattr(
        nats.nkey,
        "claims",
        lambda value: {"nats": {"pub": {"allow": ["$JS.API.CONSUMER.INFO.>"]}}} if value == "jwt" else None,
    )
    message = SimpleNamespace(data=event().encode(), metadata=SimpleNamespace(num_delivered=4), headers=None)
    term = mock.AsyncMock()
    monkeypatch.setattr(nats, "_term", term)
    js = SimpleNamespace(
        _nc=SimpleNamespace(max_payload=1048576),
        stream_info=mock.AsyncMock(side_effect=AssertionError("metadata is forbidden")),
        publish=mock.AsyncMock(return_value=SimpleNamespace(duplicate=False)),
    )
    subscription = SimpleNamespace(fetch=mock.AsyncMock(return_value=[message]))
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(
            loop, subscription, js, QueuePolicy(max_deliver=3), "queue.work", credentials="old-creds"
        )
        assert consumer.fetch(1, 100) == []
        js.stream_info.assert_not_awaited()
        assert js.publish.await_args.kwargs["stream"] == "AGENTIHOOKS_DEAD"
        term.assert_awaited_once_with(message)
    finally:
        loop.close()


@pytest.mark.parametrize("error", [asyncio.TimeoutError, nats.FetchTimeout])
def test_a_fetch_that_times_out_returns_no_deliveries(error):
    subscription = SimpleNamespace(fetch=mock.AsyncMock(side_effect=error()))
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(loop, subscription, SimpleNamespace(), POLICY, "queue.work")
        assert consumer.fetch(1, 100) == []
    finally:
        loop.close()
    subscription.fetch.assert_awaited_once_with(1, timeout=0.1)


def test_a_dead_consumer_keeps_a_server_side_attempt_cap(bus):
    bus.dead.consumer("dead-reader", "dead.>")
    config = _consumer_config(bus, "AGENTIHOOKS-DEAD", "dead-reader")
    assert config.max_deliver == 3
    assert config.filter_subject == "dead.>"


def test_the_dead_stream_uses_the_configured_dedupe_window(url):
    opened = nats.open_bus(BusConfig(backend="nats", url=url, dedupe_window_ms=1_234))
    try:
        config = opened._loop.run(opened._js.stream_info("AGENTIHOOKS-DEAD")).config
        assert config.duplicate_window == 1.234
    finally:
        opened.close()


def test_reopening_a_capped_consumer_enables_dead_letter_handling(bus):
    config = api.ConsumerConfig(
        durable_name="legacy",
        filter_subject="swarm.>",
        max_deliver=3,
        ack_wait=1.0,
    )
    bus._loop.run(bus._js.add_consumer(nats.EVENT_STREAM, config=config))
    bus.events.consumer("legacy", "swarm.>")
    assert _consumer_config(bus, nats.EVENT_STREAM, "legacy").max_deliver == -1


def _bind(bus: nats.NatsBus, part: str, durable: str, policy: QueuePolicy) -> api.ConsumerConfig:
    if part == "queue":
        bus.queue(durable, policy)
        return _consumer_config(bus, nats.queue_stream(durable), durable)
    log, stream, subject = {
        "events": (bus.events, nats.EVENT_STREAM, "swarm.>"),
        "dead": (bus.dead, nats.DEAD_STREAM, "dead.>"),
    }[part]
    log.consumer(durable, subject, policy)
    return _consumer_config(bus, stream, durable)


@contextmanager
def _new_hub(url: str) -> Iterator[tuple[nats.NatsBus, mock.AsyncMock]]:
    opened = nats.open_bus(BusConfig(backend="nats", url=url, queue=LOG_POLICY))
    try:
        with mock.patch.object(opened._js, "add_consumer", mock.AsyncMock(wraps=opened._js.add_consumer)) as writes:
            yield opened, writes
    finally:
        opened.close()


def _settings(config: api.ConsumerConfig) -> api.ConsumerConfig:
    return replace(config, name=None, durable_name=None, metadata=None, filter_subject=None)


@pytest.mark.feature("hub-reader-binds-without-a-write")
@pytest.mark.parametrize(
    ("part", "policy"),
    [
        ("events", LOG_POLICY),
        ("events", POLICY),
        ("events", IDLE_POLICY),
        ("dead", LOG_POLICY),
        ("dead", POLICY),
        ("queue", LOG_POLICY),
        ("queue", POLICY),
    ],
)
def test_a_new_hub_binds_a_reader_with_unchanged_settings_without_a_write(
    bus: nats.NatsBus, url: str, part: str, policy: QueuePolicy
) -> None:
    stored = _bind(bus, part, "reader", policy)
    with _new_hub(url) as (hub, writes):
        assert _bind(hub, part, "reader", policy) == stored
        assert writes.await_count == 0


@pytest.mark.feature("hub-reader-binds-without-a-write")
@pytest.mark.parametrize(
    ("part", "old", "wanted"),
    [
        ("events", LOG_POLICY, replace(LOG_POLICY, ack_wait_ms=2_000)),
        ("events", LOG_POLICY, POLICY),
        ("events", POLICY, LOG_POLICY),
        ("events", POLICY, replace(POLICY, backoff_ms=(200, 600, 800))),
        ("events", LOG_POLICY, IDLE_POLICY),
        ("events", IDLE_POLICY, LOG_POLICY),
        ("dead", LOG_POLICY, replace(LOG_POLICY, max_deliver=4)),
        ("queue", LOG_POLICY, POLICY),
    ],
)
def test_a_new_hub_writes_a_changed_setting_once_and_starts_on_it(
    bus: nats.NatsBus, url: str, part: str, old: QueuePolicy, wanted: QueuePolicy
) -> None:
    before = _bind(bus, part, "reader", old)
    with _new_hub(url) as (hub, writes):
        after = _bind(hub, part, "reader", wanted)
        assert writes.await_count == 1
        assert _settings(after) != _settings(before)
        assert _settings(after) == _settings(_bind(hub, part, "fresh", wanted))


@pytest.mark.feature("hub-reader-binds-without-a-write")
def test_a_new_hub_writes_the_second_filter_of_an_old_reader_once(bus: nats.NatsBus, url: str) -> None:
    old = nats._consumer_config("reader", "swarm.>", LOG_POLICY)
    bus._loop.run(bus._js.add_consumer(nats.EVENT_STREAM, config=old))
    with _new_hub(url) as (hub, writes):
        assert _bind(hub, "events", "reader", LOG_POLICY).filter_subjects == ["swarm.>", "legacy.swarm.>"]
        assert writes.await_count == 1


def test_a_lost_termination_does_not_duplicate_a_dead_letter_after_dedupe_expiry(url, monkeypatch):
    opened = nats.open_bus(BusConfig(backend="nats", url=url, dedupe_window_ms=100))
    try:
        queue = opened.queue("work", QueuePolicy(max_deliver=1, ack_wait_ms=100))
        queue.offer(event())
        delivery = queue.take(500)
        delivery.nak()
        original_term = nats._term

        async def refuse(message):
            assert message.data == event().encode()
            raise OSError("termination lost")

        with monkeypatch.context() as patch:
            patch.setattr(nats, "_term", refuse)
            with pytest.raises(OSError, match="^termination lost$"):
                queue.take(500)
        assert nats._term == original_term
        time.sleep(0.2)
        assert queue.take(500) is None
        reader = opened.dead.consumer("dead", "dead.>")
        letters = reader.fetch(2, 100)
        assert len(letters) == 1
        letters[0].ack()
        assert opened._loop.run(opened._js.stream_info(nats.queue_stream("work"))).state.messages == 0
    finally:
        opened.close()


@pytest.mark.parametrize("stored_id", ["expected", "other"])
def test_a_dead_letter_publish_refusal_requires_the_same_retained_event(stored_id):
    letter = nats.dead_letter(event(), "queue.work", 3)
    stored = letter if stored_id == "expected" else event("other")
    refusal = APIError(code=400, err_code=10071, description="subject sequence differs")
    js = SimpleNamespace(
        _nc=SimpleNamespace(max_payload=1048576),
        stream_info=mock.AsyncMock(side_effect=NotFoundError()),
        publish=mock.AsyncMock(side_effect=refusal),
        get_last_msg=mock.AsyncMock(return_value=SimpleNamespace(data=stored.encode())),
    )
    loop = nats._Loop()
    try:
        if stored_id == "expected":
            assert loop.run(nats._publish_dead(js, event(), "queue.work", 3)) is None
        else:
            with pytest.raises(APIError) as raised:
                loop.run(nats._publish_dead(js, event(), "queue.work", 3))
            assert raised.value is refusal
        js.get_last_msg.assert_awaited_once_with("AGENTIHOOKS-DEAD", f"dead.s.{letter.id}")
    finally:
        loop.close()


def test_the_state_store_is_shared_per_bucket(bus):
    assert bus.state("tasks") is bus.state("tasks")
    assert bus.state("tasks") is not bus.state("hives")


def test_state_conflicts_name_the_key_and_revision(bus):
    store = bus.state("tasks")
    revision = store.create("k", b"v1")
    with pytest.raises(StateConflict, match=r"^state key 'k' exists$"):
        store.create("k", b"v2")
    with pytest.raises(StateConflict, match=rf"^state key 'k' is not at revision {revision + 1}$"):
        store.update("k", b"v2", revision + 1)


def test_watch_yields_an_empty_value_and_starts_at_the_first_revision(bus):
    store = bus.state("tasks")
    store.create("k", b"")
    store.update("k", b"v2", 1)
    assert [(e.value, e.revision) for e in islice(store.watch("k"), 3)] == [(b"", 1), (b"v2", 2)]
