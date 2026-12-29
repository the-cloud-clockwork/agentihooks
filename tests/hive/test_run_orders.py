from dataclasses import replace
from types import ModuleType
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from scripts.hive.run_orders import RunOrder

pytestmark = pytest.mark.unit


@pytest.fixture
def setup() -> "tuple[Any, ModuleType, RunOrder]":
    from scripts.hive import run_orders
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    order = run_orders.RunOrder(
        "run-1", "grade", "case text", "agentihooks", "owner@fixture", ("build", "lint", "test"), "host", 9000
    )
    return redis, run_orders, order


def test_a_run_order_round_trips_through_its_hive_stream(setup: "tuple[Any, ModuleType, RunOrder]") -> None:
    from scripts.hive import registry
    from scripts.hive.orders import RECEIPT_SECONDS, Ack

    redis, run_orders, order = setup
    store = run_orders.RunOrders(redis)
    assert store.stream("host") == f"{registry.key('host')}:run-orders"
    assert store.receipt(order) == f"{registry.key('host')}:run-order:run-1"
    sent = store.send("host", order)
    [(item, fields)] = redis.xrange(store.stream("host"))
    assert sent == item
    assert run_orders.RunOrder.decode(fields["order"]) == order
    assert redis.hget(store.receipt(order), "sent") == "1"
    assert redis.ttl(store.receipt(order)) == RECEIPT_SECONDS
    assert store.ack(order) is None
    store.finish("host", item, order, Ack("done", {"host_id": "host"}))
    store.finish("host", item, order, Ack("failed", {}, "late"))
    assert store.ack(order) == Ack("done", {"host_id": "host"})
    assert not redis.exists(f"{store.stream('host')}:acks")
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.feature("hive-run-order-first-receipt")
def test_a_second_send_of_one_run_order_returns_the_first_receipt(
    setup: "tuple[Any, ModuleType, RunOrder]",
) -> None:
    redis, run_orders, order = setup
    store = run_orders.RunOrders(redis)
    first = store.send("host", order)
    assert first is not None
    assert store.send("host", replace(order, expires_at=9999)) == first
    [(item, fields)] = redis.xrange(store.stream("host"))
    assert item == first
    assert run_orders.RunOrder.decode(fields["order"]) == order


@pytest.mark.feature("hive-run-order-first-receipt")
def test_a_send_after_the_run_order_finished_returns_the_first_receipt(
    setup: "tuple[Any, ModuleType, RunOrder]",
) -> None:
    from scripts.hive.orders import Ack

    redis, run_orders, order = setup
    store = run_orders.RunOrders(redis)
    first = store.send("host", order)
    assert first is not None
    store.finish("host", first, order, Ack("done", {"host_id": "host"}))
    assert store.send("host", order) == first
    assert redis.xlen(store.stream("host")) == 0
    assert store.ack(order) == Ack("done", {"host_id": "host"})


@pytest.mark.feature("hive-run-order-first-receipt")
def test_a_send_beaten_by_another_sender_returns_the_winning_receipt(
    setup: "tuple[Any, ModuleType, RunOrder]", monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.store_double import StoreDouble

    redis, run_orders, order = setup
    store, rival = run_orders.RunOrders(redis), run_orders.RunOrders(StoreDouble(redis.server))
    encode = run_orders.RunOrder.encode
    won: list[str | None] = []

    def beaten(sent: "RunOrder") -> str:
        if sent == order and not won:
            won.append(rival.send("host", replace(order, owner="rival@fixture")))
        return encode(sent)

    monkeypatch.setattr(run_orders.RunOrder, "encode", beaten)
    receipt = store.send("host", order)
    [(item, fields)] = redis.xrange(store.stream("host"))
    assert won == [item]
    assert receipt == item
    assert run_orders.RunOrder.decode(fields["order"]).owner == "rival@fixture"


def test_a_run_order_for_another_hive_is_not_sent(setup: "tuple[Any, ModuleType, RunOrder]") -> None:
    redis, run_orders, order = setup
    store = run_orders.RunOrders(redis)
    assert store.send("other", order) is None
    assert redis.keys() == []
