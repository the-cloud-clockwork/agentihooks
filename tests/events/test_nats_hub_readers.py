from collections.abc import Callable
from contextlib import closing
from typing import Any, cast

import pytest
from nats.js.api import ConsumerInfo
from nats.js.errors import NotFoundError

from scripts.events import nats
from scripts.events.subjects import consumer_name, stream_name, subject
from tests.events.test_nats_open_swarms import started
from tests.events.test_scoped_nats import event
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit
DURABLE = "hub-reader-proof"
TOPIC = "swarm.*.execution.started"


def selected(bus: nats.NatsBus, states: dict[str, str]) -> None:
    select: Callable[..., None] = getattr(bus, "select_swarms", lambda *_: None)
    select(lambda swarms: {swarm for swarm in swarms if states.get(swarm) in {"stopped", "drained"}}, (DURABLE,))


def information(bus: nats.NatsBus, swarm: str, durable: str = DURABLE) -> ConsumerInfo | None:
    raw = cast(Any, bus)
    try:
        return raw._loop.run(raw._js.consumer_info(stream_name(swarm, "EVENTS"), consumer_name(durable)))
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
            reader = hub.events.consumer(DURABLE, TOPIC)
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


@pytest.mark.feature("hub-readers-running-swarms")
def test_ending_removes_only_hub_readers_and_restart_replays_pending_events(signer: Any) -> None:
    states = {"active": "running", "ending": "running"}
    with closing(started(signer)) as old:
        publish(old, "ending", "acknowledged")
        outsider = old.for_swarm("ending").events.consumer("archive-reader", TOPIC)
        assert outsider.fetch(1, 2000)
        with closing(started(signer)) as hub:
            selected(hub, states)
            reader = hub.events.consumer(DURABLE, TOPIC)
            first = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in first] == ["acknowledged"]
            first[0].ack()
            acknowledged = information(hub, "ending")
            assert acknowledged is not None
            assert acknowledged.ack_floor.stream_seq == 1
            publish(old, "ending", "pending")
            pending = reader.fetch(10, 2000)
            assert [delivery.event.id for delivery in pending] == ["pending"]
            states["ending"] = "stopped"
            assert reader.fetch(10, 2000) == []
            assert information(hub, "ending") is None
            assert information(hub, "ending", "archive-reader") is not None
            raw = cast(Any, hub)
            assert raw._loop.run(raw._js.stream_info(stream_name("ending", "EVENTS"))).state.messages == 2
        publish(old, "ending", "while-ended")
        states["ending"] = "running"
        with closing(started(signer)) as reopened:
            selected(reopened, states)
            again = reopened.events.consumer(DURABLE, TOPIC).fetch(10, 2000)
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
            reader = hub.events.consumer(DURABLE, TOPIC)
            for delivery in reader.fetch(10, 2000):
                delivery.ack()
            before = information(hub, "kept")
            assert before is not None
            states["ending"] = "drained"
            reader.fetch(10, 2000)
            kept = information(hub, "kept")
            assert kept is not None
            assert kept.created == before.created
            assert kept.ack_floor.stream_seq == before.ack_floor.stream_seq == 1
        publish(old, "kept", "after")
        with closing(started(signer)) as restarted:
            selected(restarted, states)
            deliveries = restarted.events.consumer(DURABLE, TOPIC).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["after"]
            for delivery in deliveries:
                delivery.ack()


@pytest.mark.feature("hub-readers-running-swarms")
def test_generic_archive_access_still_reads_ended_streams(signer: Any) -> None:
    with closing(started(signer)) as old:
        publish(old, "archive", "saved")
        with closing(started(signer)) as reader:
            deliveries = reader.events.consumer("archive-reader", TOPIC).fetch(10, 2000)
            assert [delivery.event.id for delivery in deliveries] == ["saved"]
            deliveries[0].ack()
