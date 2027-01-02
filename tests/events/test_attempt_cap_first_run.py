from dataclasses import replace

import pytest

from scripts.events import Delivery
from tests.events import test_bus_contract as contract

pytest_plugins = ["tests.events.test_bus_contract"]


@pytest.mark.feature("attempt-cap-contract-first-run")
@pytest.mark.parametrize("order", [-1, 1], ids=["ready-before", "ready-after"])
def test_attempt_cap_keeps_all_three_deliveries_across_readiness_ordering(
    channel: contract.Channel, harness: contract.Harness, order: int
) -> None:
    elapsed = 0
    ready_at = 0
    attempts: list[int] = []
    waits: list[int] = []

    def advance(ms: int) -> None:
        nonlocal elapsed
        waits.append(ms)
        elapsed += ms
        harness.advance(ms)

    def take() -> list[Delivery]:
        nonlocal ready_at
        if attempts and attempts[-1] < 3 and elapsed + harness.poll_ms < ready_at:
            return []
        deliveries = channel.take()
        if deliveries:
            attempts.extend(delivery.attempt for delivery in deliveries)
            offset = harness.poll_ms + max(1, harness.margin_ms // 2)
            ready_at = elapsed + harness.policy.ack_wait_ms + order * offset
        return deliveries

    contract.test_an_event_is_never_delivered_past_the_attempt_cap(
        replace(channel, take=take), replace(harness, advance=advance)
    )

    assert attempts == [1, 2, 3]
    assert len(waits) == 4
    assert all(wait <= harness.policy.ack_wait_ms + harness.margin_ms for wait in waits[:3])
