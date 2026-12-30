import asyncio
import json
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from nats.errors import TimeoutError as BusTimeout
from nats.js import JetStreamContext

from scripts.events import nats, nats_batch
from scripts.events.bus import ReadyConsumer
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from tests.events import nats_server


def subscription(messages: Sequence[object]) -> SimpleNamespace:
    return SimpleNamespace(
        pending_msgs=0,
        _sub=SimpleNamespace(next_msg=AsyncMock(side_effect=messages)),
        _nc=SimpleNamespace(publish=AsyncMock()),
        _nms="next",
        _deliver="reply",
    )


@pytest.mark.unit
@pytest.mark.feature("event-fetch-visits-every-log")
def test_ready_pull_omits_expiry_and_returns_before_a_lingering_pull() -> None:
    message = SimpleNamespace(headers=None)
    empty = SimpleNamespace(headers={"Status": "404"})
    sub = subscription([message, empty])
    assert asyncio.run(nats_batch.available(cast(JetStreamContext.PullSubscription, sub), 3, 1)) == [message]
    args = sub._nc.publish.call_args.args
    assert args[0] == "next"
    assert json.loads(args[1]) == {"batch": 3, "no_wait": True}
    assert args[2] == "reply"
    assert sub._nc.publish.await_count == 1


@pytest.mark.unit
@pytest.mark.feature("event-fetch-visits-every-log")
def test_ready_pull_keeps_partial_messages_when_its_reply_guard_ends() -> None:
    message = SimpleNamespace(headers=None)
    sub = subscription([message, BusTimeout()])
    assert asyncio.run(nats_batch.available(cast(JetStreamContext.PullSubscription, sub), 3, 1)) == [message]


@pytest.mark.unit
@pytest.mark.feature("event-fetch-visits-every-log")
def test_ready_skips_payload_chunks_within_its_shared_reply_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events.config import QueuePolicy

    chunk = Envelope("chunk", "dead_payload_chunk", "rig", "task", "key", 0, 0, "proof", {})
    logical = Envelope("logical", "dead_lettered", "rig", "task", "key", 0, 0, "proof", {})
    messages = [
        SimpleNamespace(
            data=event.encode(), metadata=SimpleNamespace(num_delivered=1, stream=nats.DEAD_STREAM), headers=None
        )
        for event in (chunk, logical)
    ]
    sub = subscription(messages)
    terminate = AsyncMock()
    monkeypatch.setattr(nats, "_term", terminate)
    monkeypatch.setattr(nats, "_hydrate_dead", AsyncMock(return_value=logical))
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(
            loop,
            cast(JetStreamContext.PullSubscription, sub),
            cast(JetStreamContext, SimpleNamespace()),
            QueuePolicy(),
            "parts",
        )
        assert [delivery.event.id for delivery in consumer.ready(1, 100)] == ["logical"]
        terminate.assert_awaited_once_with(messages[0])
    finally:
        loop.close()


@pytest.mark.feature("event-fetch-visits-every-log")
@pytest.mark.wall_clock
def test_ready_nats_deliveries_preserve_order_acknowledgement_and_empty_round_bound(tmp_path: Path) -> None:
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(url=url))
        try:
            consumer = cast(ReadyConsumer, bus.events.consumer("ready-proof", "swarm.>"))
            for index in range(3):
                event = Envelope(str(index), "task", "rig", "task", str(index), index, 0, "proof", {})
                assert bus.events.publish("swarm.rig.task", event)
            deliveries = consumer.ready(10, 100)
            assert [delivery.event.id for delivery in deliveries] == ["0", "1", "2"]
            for delivery in deliveries:
                delivery.ack()
            began = time.monotonic()
            assert consumer.ready(10, 100) == []
            assert time.monotonic() - began < 0.1
            assert consumer.ready(10, 100) == []
        finally:
            bus.close()
