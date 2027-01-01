from unittest.mock import Mock

import pytest
from nats.js.errors import ServiceUnavailableError

from scripts.ci_lab.inbox import BusInbox
from scripts.events.bus import Consumer
from tests.ci_lab.test_scheduler_intake import head


@pytest.mark.feature("lab-scheduler-service-refusal")
@pytest.mark.parametrize("before", [False, True])
def test_a_refused_fetch_ends_only_intake_and_the_next_pass_takes_ordered_heads(
    before: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second, third = head(1), head(2), head(3)
    refused = ServiceUnavailableError()
    consumer = Mock(spec=Consumer)
    replayed = [second, third] if before else [first, second, third]
    consumer.fetch.side_effect = ([[first]] if before else []) + [refused, replayed, []]
    inbox = BusInbox(consumer, batch=1 if before else 3)

    collected = inbox.heads()

    assert [item.event.head for item in collected] == ([first.event.data["head"]] if before else [])
    assert not any(delivery.acked for delivery in (first, second, third))
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("intake fetched ")
    assert "ServiceUnavailableError" in lines[0]
    inbox.confirm()
    assert first.acked is before

    collected = inbox.heads()

    assert [item.event.head for item in collected] == [delivery.event.data["head"] for delivery in replayed]
    assert not second.acked and not third.acked
    inbox.confirm()
    assert all(delivery.acked for delivery in (first, second, third))


@pytest.mark.feature("lab-scheduler-service-refusal")
@pytest.mark.parametrize("already_failed", [False, True])
def test_a_store_that_stays_unavailable_past_the_intake_bound_still_raises(
    already_failed: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 100.0

    def clock() -> float:
        return now

    monkeypatch.setattr("time.monotonic", clock)
    refused = ServiceUnavailableError()
    consumer = Mock(spec=Consumer)
    consumer.fetch.side_effect = refused
    inbox = BusInbox(consumer)

    if already_failed:
        assert inbox.heads() == []
        inbox.confirm()
    now += 120.0

    with pytest.raises(ServiceUnavailableError) as failure:
        inbox.heads()

    assert failure.value is refused
    assert consumer.fetch.call_count == 1


@pytest.mark.feature("lab-scheduler-service-refusal")
def test_a_successful_empty_fetch_resets_the_intake_outage_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0

    def clock() -> float:
        return now

    monkeypatch.setattr("time.monotonic", clock)
    refused = ServiceUnavailableError()
    consumer = Mock(spec=Consumer)
    consumer.fetch.side_effect = [refused, [], refused, refused]
    inbox = BusInbox(consumer)

    assert inbox.heads() == []
    now += 119.0
    assert inbox.heads() == []
    now += 119.0
    assert inbox.heads() == []
    now += 1.0
    with pytest.raises(ServiceUnavailableError) as failure:
        inbox.heads()

    assert failure.value is refused
    assert consumer.fetch.call_count == 3


@pytest.mark.feature("lab-scheduler-service-refusal")
def test_an_unrelated_fetch_error_still_ends_intake() -> None:
    consumer = Mock(spec=Consumer)
    refused = ValueError("bad fetch")
    consumer.fetch.side_effect = refused
    inbox = BusInbox(consumer)

    with pytest.raises(ValueError) as failure:
        inbox.heads()

    assert failure.value is refused
    assert consumer.fetch.call_count == 1
