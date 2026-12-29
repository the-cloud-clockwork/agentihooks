from collections.abc import Callable

import pytest

from scripts.feature_checks import run_order_first_receipt
from scripts.hive.run_orders import RunOrder, RunOrders
from scripts.swarm import fresh_proof

type Send = Callable[[RunOrders, str, RunOrder], str | None]


def silent(orders: RunOrders, hive: str, order: RunOrder) -> str | None:
    """The send before the repair, whose repeat adds nothing and answers nothing."""
    if orders.redis.hexists(orders.receipt(order), "sent"):
        return None
    orders.redis.hset(orders.receipt(order), {"sent": "1"})
    return orders.redis.xadd(orders.stream(hive), {"order": order.encode()})


def doubled(orders: RunOrders, hive: str, order: RunOrder) -> str | None:
    """A send whose repeat answers the first receipt and still adds a second order."""
    orders.redis.xadd(orders.stream(hive), {"order": order.encode()})
    return "1-0"


@pytest.mark.feature("hive-run-order-first-receipt")
def test_the_registered_check_passes_on_the_installed_send() -> None:
    assert fresh_proof.CHECKS["run-order-first-receipt"] is run_order_first_receipt.returned
    assert run_order_first_receipt.returned() is True


@pytest.mark.feature("hive-run-order-first-receipt")
@pytest.mark.parametrize("send", [silent, doubled])
def test_the_check_fails_on_a_lost_receipt_and_on_a_second_order(monkeypatch: pytest.MonkeyPatch, send: Send) -> None:
    monkeypatch.setattr(RunOrders, "send", send)
    assert run_order_first_receipt.returned() is False
