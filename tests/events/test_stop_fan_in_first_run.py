from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.events import test_scoped_nats as scoped

pytestmark = pytest.mark.unit


@pytest.mark.feature("stop-fan-in-first-run")
def test_stop_fan_in_consumes_separate_stream_batches_with_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    deliveries = [Mock(event=SimpleNamespace(swarm=name)) for name in ("old", "rig", "other")]
    consumer = Mock(fetch=Mock(side_effect=[[delivery] for delivery in deliveries]))
    hub = Mock()
    hub.stops.consumer.return_value = consumer
    clock = iter((0.0, 0.125, 0.25, 0.375))
    monkeypatch.setattr(scoped, "monotonic", lambda: next(clock), raising=False)

    scoped.test_hub_fans_in_scoped_stop_streams_and_the_legacy_events_stream(hub)

    assert [call.args[1] for call in consumer.fetch.call_args_list] == [875, 750, 625]
    for delivery in deliveries:
        delivery.ack.assert_called_once_with()


@pytest.mark.feature("stop-fan-in-first-run")
def test_stop_fan_in_reports_missing_streams_when_its_original_deadline_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    consumer = Mock(fetch=Mock(return_value=[]))
    hub = Mock()
    hub.stops.consumer.return_value = consumer
    clock = iter((0.0, 0.125, 0.5, 1.0))
    monkeypatch.setattr(scoped, "monotonic", lambda: next(clock), raising=False)

    with pytest.raises(AssertionError):
        scoped.test_hub_fans_in_scoped_stop_streams_and_the_legacy_events_stream(hub)

    assert [call.args[1] for call in consumer.fetch.call_args_list] == [875, 500]
