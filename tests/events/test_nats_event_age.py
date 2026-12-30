from collections.abc import Iterator
from pathlib import Path

import pytest
from nats.js.api import StreamConfig
from nats.js.errors import APIError

from scripts.events import nats, nats_replicas
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope, create
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import STOPS, stream_name, subject
from tests.events import nats_server

pytestmark = pytest.mark.unit


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as running:
        yield running


def _bus(url: str) -> nats.NatsBus:
    return nats.open_bus(BusConfig(backend="nats", url=url, scoped=True, dedupe_window_ms=120_000))


def _event() -> Envelope:
    return create(type="started", swarm="rig", entity="task", key="work", version=1, author="probe", data={})


@pytest.mark.feature("handled-streams-open-any-age")
@pytest.mark.parametrize("legacy", [False, True])
def test_an_existing_events_stream_keeps_its_age_messages_dedupe_and_reader_position(url: str, legacy: bool) -> None:
    bus = _bus(url)
    name = legacy_stream_name("rig", "EVENTS") if legacy else stream_name("rig", "EVENTS")
    first, second = _event(), _event()
    try:
        before = bus._loop.run(
            bus._js.add_stream(
                StreamConfig(
                    name=name, subjects=[f"{subject('rig', 'events')}.>"], duplicate_window=120.0, max_age=1_209_600
                )
            )
        )
        assert bus._loop.run(nats._publish(bus._js, subject("rig", "events", "started"), name, first))
        own = bus.for_swarm("rig")
        reader = own.events.consumer("age-reader", "swarm.rig.>")
        [delivered] = reader.fetch(1, 1000)
        assert delivered.event == first
        delivered.ack()
        created = reader.created
        assert own.events.publish(subject("rig", "execution", "started"), second)
    finally:
        bus.close()
    bus = _bus(url)
    try:
        own = bus.for_swarm("rig")
        assert not own.events.publish(subject("rig", "execution", "started"), first)
        reader = own.events.consumer("age-reader", "swarm.rig.>")
        assert reader.created == created
        [delivered] = reader.fetch(10, 1000)
        assert delivered.event == second
        delivered.ack()
        assert reader.fetch(1, 100) == []
        after = bus._loop.run(bus._js.stream_info(name))
        assert after.config == before.config
        assert after.created == before.created
        assert after.state.messages == 2
    finally:
        bus.close()


@pytest.mark.feature("handled-streams-open-any-age")
@pytest.mark.parametrize("drift", ["subjects", "duplicate_window", "max_msgs"])
def test_age_does_not_hide_another_events_stream_setting(url: str, drift: str) -> None:
    bus = _bus(url)
    name = stream_name("rig", "EVENTS")
    settings = StreamConfig(
        name=name, subjects=[f"{subject('rig', 'events')}.>"], duplicate_window=120.0, max_age=1_209_600
    )
    setattr(settings, drift, {"subjects": ["another.>"], "duplicate_window": 30.0, "max_msgs": 99}[drift])
    try:
        before = bus._loop.run(bus._js.add_stream(settings))
        with pytest.raises(APIError) as caught:
            bus.for_swarm("rig")
        assert caught.value.err_code == nats_replicas.NAME_IN_USE
        after = bus._loop.run(bus._js.stream_info(name))
        assert after.config == before.config
        assert after.created == before.created
    finally:
        bus.close()


@pytest.mark.feature("handled-streams-open-any-age")
@pytest.mark.parametrize("resource", ["DEAD", STOPS])
def test_dead_and_stop_streams_still_refuse_a_different_age(url: str, resource: str) -> None:
    bus = _bus(url)
    name = stream_name("rig", resource)
    try:
        before = bus._loop.run(
            bus._js.add_stream(
                StreamConfig(
                    name=name,
                    subjects=[f"{subject('rig', resource.lower())}.>"],
                    duplicate_window=120.0,
                    max_age=1_209_600,
                )
            )
        )
        with pytest.raises(APIError) as caught:
            bus.for_swarm("rig")
        assert caught.value.err_code == nats_replicas.NAME_IN_USE
        assert bus._loop.run(bus._js.stream_info(name)).config == before.config
    finally:
        bus.close()


@pytest.mark.feature("handled-streams-open-any-age")
def test_the_fresh_check_is_registered_and_rejects_lost_age_preservation(monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import Any

    from nats.js.api import StreamInfo

    from scripts.feature_checks import event_stream_age
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["event-stream-age"] is event_stream_age.opened_unchanged
    assert event_stream_age.opened_unchanged()
    create_stream = nats_replicas.create

    async def lost_age(*args: Any, **kwargs: Any) -> StreamInfo:
        kwargs["keep_age"] = False
        return await create_stream(*args, **kwargs)

    monkeypatch.setattr(nats_replicas, "create", lost_age)
    assert not event_stream_age.opened_unchanged()
