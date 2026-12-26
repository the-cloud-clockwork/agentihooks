"""The master drain order tick step orders each master off a draining hive once, only while another hive takes it."""

from dataclasses import replace
from importlib import import_module
from typing import Any

import pytest

from scripts.hive import handoff_order, registry
from scripts.inbox.store import CLOSED, InboxStore, Item
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick import registry as tick_registry
from tests.swarm.test_master_hive_failover import NOW, hive, seated
from tests.swarm.test_tick import store  # noqa: F401


def _step() -> Any:
    import_module("scripts.tick.steps.masters")
    return {step.name: step for step in tick_registry.steps()}["master drain order"]


def _pass(swarm: RedisStore, now: int = NOW) -> list[str]:
    state = {"slug": "sw", "config": swarm.config("sw"), "store": swarm, "now_ms": now, "box": {}}
    tick: Any = import_module("scripts.swarm.tick")
    return _step().call(tick, state.__getitem__)


def _orders(swarm: RedisStore, agent: AgentRecord) -> list[Item]:
    return [item for item in InboxStore(swarm.redis).inbox(agent.seat) if handoff_order.is_order(item)]


def _drain(swarm: RedisStore, name: str, value: str = "yes") -> None:
    registry.update(swarm.redis, name, [f"draining={value}"], drain=registry.Drain("master", "maintenance"))


@pytest.mark.feature("master-drain-order")
def test_master_drain_order() -> None:
    """The master drain order step registers in group masters on the tick lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "masters",
        "tick",
        "master-drain-order",
        frozenset({"coordination", "inbox"}),
    )


@pytest.mark.feature("master-drain-order")
def test_both_masters_on_a_draining_hive_are_ordered_off_it_once(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home", login="one")
    hive(store, "vm", login="one")
    front, second = seated(store, on="home", route_kind="master-login"), seated(store, "master-2", on="home")
    assert _pass(store) == []
    _drain(store, "home")
    assert _pass(store) == [f"ordered master {agent.name} off draining hive home" for agent in (front, second)]
    assert _pass(store, NOW + 60_000) == []
    for agent in (front, second):
        [order] = _orders(store, agent)
        assert (order.sender, order.fyi) == ("operator", False)
        assert "agentihooks swarm sw handoff <doc> --reason operator" in order.text


@pytest.mark.feature("master-drain-order")
def test_a_drain_with_no_other_hive_orders_nobody(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home")
    hive(store, "vm")
    front = seated(store, on="home")
    store.update("sw", master_hives=["home"])
    _drain(store, "home")
    assert _pass(store) == []
    assert _orders(store, front) == []


@pytest.mark.feature("master-drain-order")
def test_each_seat_kind_leaves_a_draining_hive_for_its_own_next_hive(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    for name in ("home", "vm", "cluster"):
        hive(store, name, login="one")
    front, second = seated(store, on="vm"), seated(store, "master-2", on="vm")
    store.update("sw", master_hives=["home", "vm", "cluster"])
    _drain(store, "vm")
    config = store.config("sw")
    assert [master_move.refuge(store, config, agent, NOW) for agent in (front, second)] == ["home", "cluster"]
    assert [master_move.target(store, config, agent, NOW) for agent in (front, second)] == ["home", "cluster"]


@pytest.mark.feature("master-drain-order")
def test_a_login_master_is_not_ordered_off_while_no_other_hive_holds_a_login(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home", login="one")
    hive(store, "vm")
    front = seated(store, on="home", route_kind="master-login")
    _drain(store, "home")
    assert _pass(store) == []
    hive(store, "cluster", login="two")
    assert _pass(store) == [f"ordered master {front.name} off draining hive home"]


@pytest.mark.feature("master-drain-order")
def test_a_lifted_drain_withdraws_the_order_and_a_new_drain_orders_again(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home")
    hive(store, "vm", login="one")
    front = seated(store, on="home")
    _drain(store, "home")
    _pass(store)
    _drain(store, "home", "no")
    assert _pass(store) == [f"withdrew the drain order of master {front.name}: hive home takes agents again"]
    assert [item.state in CLOSED for item in _orders(store, front)] == [True]
    _drain(store, "home")
    assert _pass(store) == [f"ordered master {front.name} off draining hive home"]


@pytest.mark.feature("master-drain-order")
def test_a_master_a_hive_stop_already_ordered_off_gets_no_second_order(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home")
    hive(store, "vm", login="one")
    front = seated(store, on="home")
    text = handoff_order.ROLL.format(hive="home", slug="sw")
    InboxStore(store.redis).send(handoff_order.SENDER, front.name, text)
    _drain(store, "home")
    assert _pass(store) == []
    assert len(_orders(store, front)) == 1


@pytest.mark.feature("master-drain-order")
def test_a_hive_removal_reuses_the_drain_order_a_master_holds(store: RedisStore) -> None:  # noqa: F811
    from scripts.hive import remove

    hive(store, "home")
    hive(store, "vm", login="one")
    front = seated(store, on="home")
    _drain(store, "home")
    assert _pass(store) == [f"ordered master {front.name} off draining hive home"]
    ordered: dict[tuple[str, str], str] = {}
    remove._order(InboxStore(store.redis), ordered, [("sw", front)], handoff_order.ORDER, "home")
    [order] = _orders(store, front)
    assert ordered == {("sw", front.name): order.id}
    assert handoff_order.is_drain_order(order)


@pytest.mark.feature("master-drain-order")
@pytest.mark.parametrize(
    ("sender", "text", "expected"),
    [
        (handoff_order.SENDER, handoff_order.LEAVE, True),
        (handoff_order.SENDER, handoff_order.ROLL, False),
        ("master@sw", handoff_order.LEAVE, False),
    ],
    ids=["drain-order", "roll-order", "another-sender"],
)
def test_only_a_drain_order_of_the_operator_is_a_drain_order(sender: str, text: str, expected: bool) -> None:
    item = Item("1", sender, "front", text.format(hive="home", slug="sw"), "pending", NOW, NOW)
    assert handoff_order.is_drain_order(item) is expected


@pytest.mark.feature("master-drain-order")
def test_the_order_of_a_master_that_left_never_reaches_its_successor(store: RedisStore) -> None:  # noqa: F811
    hive(store, "home")
    hive(store, "vm", login="one")
    front = seated(store, on="home")
    _drain(store, "home")
    _pass(store)
    store.put_agent("sw", replace(front, state="finished"))
    assert _pass(store) == []
    assert [item.state in CLOSED for item in _orders(store, front)] == [True]


@pytest.mark.feature("master-drain-order")
@pytest.mark.parametrize("text", [handoff_order.ORDER, handoff_order.ROLL, handoff_order.LEAVE])
@pytest.mark.parametrize("taken", [True, False])
def test_a_hive_order_ends_with_the_master_and_its_other_mail_stays(
    store: RedisStore,  # noqa: F811
    text: str,
    taken: bool,
) -> None:
    from scripts.inbox import exits

    hive(store, "home")
    front = seated(store, on="home")
    inbox = InboxStore(store.redis)
    order = inbox.send(handoff_order.SENDER, front.name, text.format(hive="home", slug="sw"))
    kept = inbox.send("operator", front.name, "Ship the release")
    if taken:
        inbox.read(order.id, front.name)
    exits.settle(inbox, front.name, front.seat, "exited")
    assert inbox.get(order.id).state in CLOSED
    assert inbox.get(kept.id).state not in CLOSED
