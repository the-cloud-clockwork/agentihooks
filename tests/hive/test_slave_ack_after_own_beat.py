"""A start whose agent already works completes on its hive's answer, in every lane and not only for a master."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive.orders import Ack, Start
from scripts.swarm import lease, tick
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import SwarmError
from tests.hive.test_controller_launch import order_for, request_for
from tests.hive.test_controller_launch import setup as setup

TARGET = {"host_id": "remote", "process_namespace": "namespace", "pid": 12, "pid_start": 34}


def answered(setup: SimpleNamespace, lane: str) -> tuple[Start, Ack]:
    """An admitted start of the lane and the live answer its hive gave for it."""
    request = request_for(setup, lane=lane)
    selected = setup.launcher.select(setup.config, "eng", request.task)
    order = replace(order_for(setup, request, selected), expires_at=lease.now_ms(setup.store) + 60_000)
    setup.launcher.slots.reserve("claude:account", order.execution_id, 6, 300_000)
    ack = Ack("live", TARGET, execution={"pane_id": "pane", "launched_at": 1234})
    setup.launcher.orders.finish(order, ack)
    return order, ack


def moved(setup: SimpleNamespace, order: Start, **fields: Any) -> None:
    registry = setup.store.execution_registry
    registry.update("fixture", replace(registry.get("fixture", order.execution_id), **fields))


def reaped(setup: SimpleNamespace) -> list[tuple[str, int]]:
    sent = setup.store.redis.xrange(setup.launcher.orders.commands("remote"))
    orders = [json.loads(fields["order"]) for _, fields in sent]
    return [(each["execution_id"], each["generation"]) for each in orders if each["action"] == "reap_execution"]


@pytest.mark.feature("slave-start-ack-own-beat")
@pytest.mark.parametrize("lane", ["slave", "eng", "ci"])
@pytest.mark.parametrize("state", ["suspect", "working"])
def test_an_agent_marked_before_its_answer_is_bound_and_not_reaped(
    setup: SimpleNamespace, lane: str, state: str
) -> None:
    order, ack = answered(setup, lane)
    moved(setup, order, state=state)
    assert setup.launcher.complete(order, ack).ok
    stored = setup.store.execution_registry.get("fixture", order.execution_id)
    assert (stored.state, stored.runtime_target, stored.pane_id) == ("working", TARGET, "pane")
    assert reaped(setup) == []


@pytest.mark.feature("slave-start-ack-own-beat")
def test_the_tick_look_that_marks_a_launching_slave_does_not_cost_its_start(setup: SimpleNamespace) -> None:
    order, ack = answered(setup, "slave")
    launching = setup.store.execution_registry.get("fixture", order.execution_id)
    silent = SimpleNamespace(observe=lambda _agent: PaneObservation("unknown"))
    engine: Any = tick
    engine._watch_remote("fixture", setup.store, None, silent, {}, launching, lease.now_ms(setup.store))
    assert setup.store.execution_registry.get("fixture", order.execution_id).state == tick.SUSPECT
    assert setup.launcher.complete(order, ack).ok
    assert reaped(setup) == []


@pytest.mark.feature("slave-start-ack-own-beat")
@pytest.mark.parametrize("state", ["suspect", "working"])
def test_an_answer_naming_another_process_than_the_bound_one_is_still_reaped(
    setup: SimpleNamespace, state: str
) -> None:
    order, ack = answered(setup, "slave")
    moved(setup, order, state=state, runtime_target={**TARGET, "pid": 99}, pane_id="pane")
    with pytest.raises(SwarmError, match="runtime target expected"):
        setup.launcher.complete(order, ack)
    assert reaped(setup) == [(order.execution_id, order.generation)]


@pytest.mark.feature("slave-start-ack-own-beat")
@pytest.mark.parametrize("state", ["finished", "ended", "retiring"])
def test_an_answer_for_a_start_that_is_over_is_still_reaped(setup: SimpleNamespace, state: str) -> None:
    order, ack = answered(setup, "slave")
    moved(setup, order, state=state)
    with pytest.raises(SwarmError, match="runtime target expected"):
        setup.launcher.complete(order, ack)
    assert reaped(setup) == [(order.execution_id, order.generation)]


@pytest.mark.feature("slave-start-ack-own-beat")
def test_an_answer_for_another_generation_is_still_reaped(setup: SimpleNamespace) -> None:
    order, ack = answered(setup, "slave")
    moved(setup, order, state="suspect")
    other = replace(order, generation=order.generation + 1)
    with pytest.raises(SwarmError, match="generation expected"):
        setup.launcher.complete(other, ack)
    assert reaped(setup) == [(order.execution_id, order.generation + 1)]
