import asyncio
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from nats.js import JetStreamContext
from nats.js.api import StreamConfig

from scripts.events import nats, nats_scope
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope, create
from scripts.events.resource_names import legacy_stream_name
from scripts.events.subjects import stream_name, subject
from tests.events import nats_server

pytestmark = [pytest.mark.unit, pytest.mark.feature("handled-events-expire")]


@dataclass
class _Page:
    streams: list[Mock]
    total: int

    def __iter__(self) -> Iterator[Mock]:
        return iter(self.streams)


def _info(name: str, age: float | None = None) -> Mock:
    return Mock(config=StreamConfig(name=name, subjects=["kept.>"], max_age=age, max_bytes=12345))


@pytest.mark.feature("handled-events-expire")
def test_settings_walk_covers_ended_and_old_names_and_changes_only_age() -> None:
    active = _info(stream_name("active", "EVENTS"))
    ended = _info(legacy_stream_name("ended", "EVENTS"), 7.0)
    shared = _info("AGENTIHOOKS-EVENTS", 7.0)
    unchanged = _info(stream_name("already", "EVENTS"), 14.0)
    dead = _info(stream_name("active", "DEAD"))
    js = Mock(
        streams_info_iterator=AsyncMock(side_effect=[_Page([active, ended], 5), _Page([shared, unchanged, dead], 5)]),
        update_stream=AsyncMock(),
    )
    assert asyncio.run(nats_scope.reconcile_event_age(cast(JetStreamContext, js), 14.0)) == {}
    assert [call.kwargs["offset"] for call in js.streams_info_iterator.await_args_list] == [0, 2]
    assert [call.kwargs["config"] for call in js.update_stream.await_args_list] == [
        replace(info.config, max_age=14.0) for info in (active, ended, shared)
    ]
    assert {call[0] for call in js.mock_calls} == {"streams_info_iterator", "update_stream"}


@pytest.mark.feature("handled-events-expire")
def test_one_failed_age_update_does_not_skip_the_next_stream_and_none_lifts_age() -> None:
    first = _info(stream_name("first", "EVENTS"), 14.0)
    second = _info(legacy_stream_name("ended", "EVENTS"), 14.0)
    js = Mock(
        streams_info_iterator=AsyncMock(return_value=_Page([first, second], 2)),
        update_stream=AsyncMock(side_effect=[RuntimeError("refused"), None]),
    )
    failed = asyncio.run(nats_scope.reconcile_event_age(cast(JetStreamContext, js), None))
    assert failed == {first.config.name: "RuntimeError: refused"}
    assert [call.kwargs["config"] for call in js.update_stream.await_args_list] == [
        replace(info.config, max_age=None) for info in (first, second)
    ]


@pytest.mark.feature("handled-events-expire")
def test_inventory_failure_and_empty_page_are_reported_without_raising() -> None:
    js = Mock(streams_info_iterator=AsyncMock(side_effect=RuntimeError("inventory unavailable")))
    failed = asyncio.run(nats_scope.reconcile_event_age(cast(JetStreamContext, js), 14.0))
    assert "inventory unavailable" in str(failed)
    js.streams_info_iterator = AsyncMock(return_value=_Page([], 1))
    failed = asyncio.run(nats_scope.reconcile_event_age(cast(JetStreamContext, js), 14.0))
    assert "did not advance" in str(failed)


@pytest.mark.feature("handled-events-expire")
def test_fresh_check_is_registered_and_rejects_an_unchanged_unlimited_stream() -> None:
    from unittest.mock import patch

    from scripts.feature_checks import event_expiry
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["event-expiry"] is event_expiry.reconciled
    assert event_expiry.reconciled()
    with patch.object(nats_scope, "reconcile_event_age", AsyncMock(return_value={})):
        assert not event_expiry.reconciled()


def _event(swarm: str) -> Envelope:
    return create(type="started", swarm=swarm, entity="task", key="work", version=1, author="probe", data={})


def _bus(url: str) -> nats.NatsBus:
    return nats.open_bus(BusConfig(backend="nats", url=url, scoped=True, dedupe_window_ms=5_000))


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as running:
        yield running


@pytest.mark.feature("handled-events-expire")
def test_short_age_expires_running_and_ended_streams_and_preserves_a_reader(url: str) -> None:
    bus = _bus(url)
    running = stream_name("rig", "EVENTS")
    ended = legacy_stream_name("ended", "EVENTS")
    try:
        own = bus.for_swarm("rig")
        assert bus._loop.run(bus._js.stream_info(running)).config.max_age == 14 * 24 * 3600
        assert bus._loop.run(bus._js.stream_info(nats.EVENT_STREAM)).config.max_age == 14 * 24 * 3600
        bus._loop.run(
            bus._js.add_stream(
                StreamConfig(name=ended, subjects=[f"{subject('ended', 'events')}.>"], duplicate_window=5.0)
            )
        )
        first, expired, kept = _event("rig"), _event("rig"), _event("rig")
        assert own.events.publish(subject("rig", "events", "started"), first)
        reader = own.events.consumer("expiry-reader", "swarm.rig.>")
        [delivered] = reader.fetch(1, 1000)
        delivered.ack()
        created = reader.created
        assert own.events.publish(subject("rig", "events", "started"), expired)
        assert bus._loop.run(nats._publish(bus._js, subject("ended", "events", "started"), ended, _event("ended")))
        time.sleep(4.0)
        assert own.events.publish(subject("rig", "events", "started"), kept)
        assert bus._loop.run(nats_scope.reconcile_event_age(bus._js, 6.0)) == {}
        until = time.monotonic() + 5.0
        live = bus._loop.run(bus._js.stream_info(running))
        old = bus._loop.run(bus._js.stream_info(ended))
        while live.state.first_seq != 3 or old.state.messages != 0:
            assert time.monotonic() < until
            time.sleep(0.02)
            live = bus._loop.run(bus._js.stream_info(running))
            old = bus._loop.run(bus._js.stream_info(ended))
        [delivered] = reader.fetch(10, 1000)
        assert delivered.event == kept
        delivered.ack()
        assert reader.fetch(1, 50) == []
        assert bus._loop.run(nats_scope.reconcile_event_age(bus._js, None)) == {}
        assert not bus._loop.run(bus._js.stream_info(running)).config.max_age
    finally:
        bus.close()
    bus = _bus(url)
    try:
        own = bus.for_swarm("rig")
        reader = own.events.consumer("expiry-reader", "swarm.rig.>")
        assert reader.created == created
        assert not own.events.publish(subject("rig", "events", "started"), kept)
        assert reader.fetch(1, 50) == []
        assert bus._loop.run(bus._js.stream_info(ended)).state.messages == 0
    finally:
        bus.close()
