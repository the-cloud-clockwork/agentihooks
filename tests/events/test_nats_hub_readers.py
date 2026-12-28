from collections.abc import Callable
from contextlib import closing
from typing import Any, cast

import pytest
from nats.js.api import ConsumerInfo
from nats.js.errors import NotFoundError

from scripts.events import nats, nats_readers
from scripts.events.config import QueuePolicy
from scripts.events.subjects import consumer_name, stream_name, subject
from tests.events.test_nats_open_swarms import started
from tests.events.test_scoped_nats import event
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit
DURABLE = "hub-reader-proof"
TOPIC = "swarm.*.execution.started"
POLICY = QueuePolicy(max_deliver=20, ack_wait_ms=60_000)


def selected(bus: nats.NatsBus, states: dict[str, str]) -> None:
    select: Callable[..., None] = getattr(bus, "select_swarms", lambda *_: None)
    select(lambda swarms: {swarm: states.get(swarm) for swarm in swarms}, (DURABLE,))


def information(bus: nats.NatsBus, swarm: str, durable: str | None = None) -> ConsumerInfo | None:
    raw = cast(Any, bus)
    try:
        return raw._loop.run(raw._js.consumer_info(stream_name(swarm, "EVENTS"), consumer_name(durable or DURABLE)))
    except NotFoundError:
        return None


def publish(bus: nats.NatsBus, swarm: str, identity: str) -> None:
    assert bus.events.publish(subject(swarm, "execution", "started"), event(swarm, identity))


@pytest.mark.parametrize("terminal", ["stopped", "drained"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_a_hub_start_opens_running_readers_only_and_reopen_restores_them(signer: Any, terminal: str) -> None:
    states = {"running": "running", "ended": terminal}
    with closing(started(signer)) as old:
        publish(old, "running", "active")
        publish(old, "ended", "ended")
        with closing(started(signer)) as hub:
            selected(hub, states)
            assert hub.open_swarms(20) == {}
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            deliveries = reader.fetch(10, 2000)
            assert {delivery.event.swarm for delivery in deliveries} == {"running"}
            assert information(hub, "ended") is None
            assert information(hub, "running") is not None
            for delivery in deliveries:
                delivery.ack()
            states["ended"] = "running"
            reopened = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in reopened] == ["ended"]
            assert information(hub, "ended") is not None
            for delivery in reopened:
                delivery.ack()


@pytest.mark.parametrize("durable", [DURABLE, "hub-proof/encoded"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_ending_removes_only_hub_readers_and_restart_replays_pending_events(
    signer: Any, durable: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{__name__}.DURABLE", durable)
    states = {"active": "running", "ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "ending", "acknowledged")
        outsider = old.for_swarm("ending").events.consumer("hub_reader_proof", TOPIC)
        assert outsider.fetch(1, 2000)
        with closing(started(signer)) as hub:
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            first = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in first] == ["acknowledged"]
            first[0].ack()
            acknowledged = information(hub, "ending")
            assert acknowledged is not None and acknowledged.ack_floor is not None
            assert acknowledged.ack_floor.stream_seq == 1
            publish(old, "ending", "pending")
            for delivery in outsider.fetch(10, 2000):
                delivery.ack()
            pending = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in pending] == ["pending"]
            states["ending"] = "stopped"
            assert reader.fetch(10, 2000) == []
            assert information(hub, "ending") is None
            assert information(hub, "ending", "hub_reader_proof") is not None
            raw = cast(Any, hub)
            assert raw._loop.run(raw._js.stream_info(stream_name("ending", "EVENTS"))).state.messages == 2
        publish(old, "ending", "while-ended")
        states["ending"] = "running"
        with closing(started(signer)) as reopened:
            selected(reopened, states)
            again = reopened.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000)
            assert [delivery.event.id for delivery in again] == ["pending", "while-ended"]
            for delivery in again:
                delivery.ack()


@pytest.mark.parametrize("state", ["running", "paused", "stopping", "unknown"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_eligible_readers_keep_their_cursor_when_another_swarm_ends(signer: Any, state: str) -> None:
    states = {"kept": state, "ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "before")
        publish(old, "ending", "ending")
        with closing(started(signer)) as hub:
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            for delivery in reader.fetch(10, 2000):
                delivery.ack()
            before = information(hub, "kept")
            assert before is not None
            states["ending"] = "drained"
            reader.fetch(10, 2000)
            kept = information(hub, "kept")
            assert kept is not None
            assert kept.ack_floor is not None and before.ack_floor is not None
            assert kept.created == before.created
            assert kept.ack_floor.stream_seq == before.ack_floor.stream_seq == 1
        publish(old, "kept", "after")
        with closing(started(signer)) as restarted:
            selected(restarted, states)
            deliveries = restarted.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["after"]
            for delivery in deliveries:
                delivery.ack()


@pytest.mark.feature("hub-readers-running-swarms")
def test_generic_archive_access_still_reads_ended_streams(signer: Any) -> None:
    with closing(started(signer)) as old:
        publish(old, "archive", "saved")
        with closing(started(signer)) as reader:
            deliveries = reader.events.consumer("hub_reader_proof", TOPIC).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["saved"]
            deliveries[0].ack()


@pytest.mark.feature("hub-readers-running-swarms")
def test_missing_records_need_two_reads_an_hour_apart_across_hub_restarts(
    signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1_000]
    monkeypatch.setattr(nats_readers, "wall_ms", lambda: now[0])
    states = {"kept": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "active")
        publish(old, "missing", "original")
        archived = old.events.consumer(DURABLE, TOPIC, POLICY)
        for delivery in archived.fetch(10, 2000):
            delivery.ack()
        with closing(started(signer)) as hub:
            selected(hub, states)
            hub.open_swarms(20)
            assert information(hub, "missing") is not None
            assert hub.events.consumer(DURABLE, TOPIC, POLICY).fetch(10, 2000) == []
        publish(old, "missing", "while-missing")
        now[0] += nats_readers.MISSING_MS - 1
        with closing(started(signer)) as hub:
            selected(hub, states)
            hub.open_swarms(20)
            assert information(hub, "missing") is not None
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            now[0] += 1
            assert reader.fetch(10, 2000) == []
            assert information(hub, "missing") is None
            states["missing"] = "running"
            deliveries = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["while-missing"]
            deliveries[0].ack()


@pytest.mark.parametrize("unknown", ["empty", "failed"])
@pytest.mark.feature("hub-readers-running-swarms")
def test_unknown_record_reads_remove_no_readers(signer: Any, unknown: str) -> None:
    unavailable = [False]

    def states(swarms: list[str]) -> dict[str, str | None]:
        if unavailable[0]:
            if unknown == "failed":
                raise ConnectionError("record service unavailable")
            return {}
        return dict.fromkeys(swarms, "running")

    with closing(started(signer)) as old:
        publish(old, "kept", "pending")
        with closing(started(signer)) as hub:
            hub.select_swarms(states, (DURABLE,))
            reader = hub.events.consumer(DURABLE, TOPIC, POLICY)
            assert reader.fetch(10, 2000)
            before = information(hub, "kept")
            assert before is not None
            unavailable[0] = True
            with pytest.raises((ConnectionError, RuntimeError)):
                reader.fetch(10, 2000)
            after = information(hub, "kept")
            assert after is not None
            assert after.created == before.created
            assert after.num_ack_pending == 1


@pytest.mark.feature("hub-readers-running-swarms")
def test_a_hub_that_missed_the_end_recovers_its_idle_reader_after_another_hub_retires_it(signer: Any) -> None:
    states = {"kept": "running"}
    with closing(started(signer)) as old:
        publish(old, "kept", "before")
        with closing(started(signer)) as first, closing(started(signer)) as second:
            selected(first, states)
            reader = first.events.consumer(DURABLE, TOPIC, POLICY)
            for delivery in reader.fetch(10, 2000):
                delivery.ack()
            publish(old, "kept", "pending")
            assert [delivery.event.id for delivery in reader.fetch(10, 2000)] == ["pending"]
            states["kept"] = "stopped"
            selected(second, states)
            second.open_swarms(20)
            assert information(second, "kept") is None
            states["kept"] = "running"
            assert reader.fetch(10, 2000) == []
            again = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in again] == ["pending"]
            again[0].ack()
