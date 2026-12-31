from unittest.mock import AsyncMock, Mock, call

import pytest
from nats.js.client import JetStreamContext
from nats.js.errors import NotFoundError, ServiceUnavailableError

from scripts.events import nats
from scripts.events.config import QueuePolicy


@pytest.mark.unit
@pytest.mark.feature("events-consumer-one-pull-subscription")
@pytest.mark.parametrize("error_type", [NotFoundError, ServiceUnavailableError])
def test_fetch_recovers_a_missing_consumer_before_retrying_once(
    monkeypatch: pytest.MonkeyPatch, error_type: type[NotFoundError] | type[ServiceUnavailableError]
) -> None:
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(
            loop, Mock(spec=JetStreamContext.PullSubscription), Mock(spec=JetStreamContext), QueuePolicy(), "recovery"
        )
        delivery = Mock(spec=nats.NatsDelivery)
        fetch = AsyncMock(side_effect=[error_type(), [delivery]])
        monkeypatch.setattr(consumer, "_fetch", fetch)

        def recover() -> None:
            assert fetch.await_count == 1

        consumer.recover = Mock(side_effect=recover)
        assert consumer.fetch(7, 80) == [delivery]
        consumer.recover.assert_called_once_with()
        assert fetch.await_args_list == [call(7, 80), call(7, 80)]
    finally:
        loop.close()


@pytest.mark.unit
@pytest.mark.feature("events-consumer-one-pull-subscription")
@pytest.mark.parametrize("error_type", [NotFoundError, ServiceUnavailableError])
@pytest.mark.parametrize("recovery", [False, True])
def test_fetch_propagates_unrecoverable_errors_without_another_retry(
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[NotFoundError] | type[ServiceUnavailableError],
    recovery: bool,
) -> None:
    loop = nats._Loop()
    try:
        consumer = nats.NatsConsumer(
            loop, Mock(spec=JetStreamContext.PullSubscription), Mock(spec=JetStreamContext), QueuePolicy(), "recovery"
        )
        error = error_type()
        fetch = AsyncMock(side_effect=error)
        monkeypatch.setattr(consumer, "_fetch", fetch)
        recover = Mock()
        if recovery:
            consumer.recover = recover
        with pytest.raises(error_type) as caught:
            consumer.fetch(7, 80)
        assert caught.value is error
        assert fetch.await_count == 1 + int(recovery)
        assert recover.call_count == int(recovery)
    finally:
        loop.close()
