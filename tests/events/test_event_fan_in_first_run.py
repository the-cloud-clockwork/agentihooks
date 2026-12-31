from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.events import test_scoped_nats as scoped


@pytest.mark.feature("event-fan-in-first-run")
def test_event_fan_in_consumes_partial_batches_with_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    deliveries = [Mock(event=SimpleNamespace(swarm=name)) for name in ("other", "rig")]
    consumer = Mock(fetch=Mock(side_effect=[[delivery] for delivery in deliveries]))
    hub = Mock()
    hub.events.consumer.return_value = consumer
    clock = iter((0.0, 0.125, 0.25))
    monkeypatch.setattr(scoped, "monotonic", lambda: next(clock))

    scoped.test_hub_fans_in_scoped_event_streams_with_existing_reactor_filters(hub)

    hub.events.consumer.assert_called_once_with("aggregate", "swarm.*.execution.started")
    assert [call.args[1] for call in consumer.fetch.call_args_list] == [875, 750]
    for delivery in deliveries:
        delivery.ack.assert_called_once_with()


@pytest.mark.feature("event-fan-in-first-run")
def test_event_fan_in_still_fails_when_a_stream_misses_the_original_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    delivery = Mock(event=SimpleNamespace(swarm="other"))
    consumer = Mock(fetch=Mock(side_effect=[[delivery], []]))
    hub = Mock()
    hub.events.consumer.return_value = consumer
    clock = iter((0.0, 0.125, 0.5, 1.0))
    monkeypatch.setattr(scoped, "monotonic", lambda: next(clock))

    with pytest.raises(AssertionError, match="rig"):
        scoped.test_hub_fans_in_scoped_event_streams_with_existing_reactor_filters(hub)

    assert [call.args[1] for call in consumer.fetch.call_args_list] == [875, 500]
    delivery.ack.assert_called_once_with()
