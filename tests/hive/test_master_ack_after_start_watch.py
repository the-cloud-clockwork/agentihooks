"""A hive master marked working by the start watch on its own hook beat still completes its acknowledgement."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_master_fallback_launch import master


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_master_the_start_watch_marked_working_before_its_ack_completes(setup: SimpleNamespace) -> None:
    from scripts.hive import orders
    from scripts.swarm import idle, lease, master_start, tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    slug = setup.config.slug
    task = master(setup)
    name = setup.store.next_name(slug, "master")
    task.update(seat="master@fixture", controller_epoch=setup.held.epoch)
    master_start.begin(setup.store, slug, name, task, lease.now_ms(setup.store))
    watch = Mock()
    watch.reported.return_value = False

    def hooks_beat_during_launch(request: SpawnRequest) -> Outcome:
        now = lease.now_ms(setup.store)
        idle.beat(setup.store.redis, slug, name, "working", now)
        with lease.fencing(setup.held.epoch):
            master_start.observe(slug, setup.config, setup.store, Mock(), watch, now)
        marked = setup.store.execution_registry.get(slug, request.task["admitted_execution_id"])
        assert (marked.state, marked.runtime_target) == ("working", {"host_id": "remote"})
        placed = tick.Placed(
            "pane", "claude", "account", profile="master", profile_decision={"validation": {"pid": 12}}
        )
        return Outcome("spawn", Status.OK, "local", placed)

    runtime = Mock()
    runtime.spawn.side_effect = hooks_beat_during_launch
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    consumer = orders.Consumer(setup.store.redis, "remote", runtime)

    def consume(_: float) -> None:
        assert consumer.poll() == 1

    setup.launcher.sleep = consume
    outcome = setup.launcher.spawn(SpawnRequest(setup.config, "master", name, task))
    assert outcome.ok
    target = {"host_id": "remote", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    stored = setup.store.execution_registry.get(slug, outcome.value.execution.execution_id)
    assert (stored.state, stored.runtime_target, stored.pane_id) == ("working", target, "pane")
    assert outcome.value.execution == stored


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_worker_marked_working_before_its_ack_is_still_refused(setup: SimpleNamespace) -> None:
    from dataclasses import replace

    from scripts.swarm.store import SwarmError
    from tests.hive.test_controller_launch import live_order

    _, order, ack = live_order(setup)
    admitted = setup.store.execution_registry.get("fixture", order.execution_id)
    setup.store.execution_registry.update("fixture", replace(admitted, state="working"))
    with pytest.raises(SwarmError, match="runtime target expected"):
        setup.launcher.complete(order, ack)


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_working_master_bound_to_another_host_is_still_refused(setup: SimpleNamespace) -> None:
    from dataclasses import replace

    from scripts.hive import placement
    from scripts.swarm.store import SwarmError
    from tests.hive.test_controller_launch import live_order

    _, order, ack = live_order(setup)
    admitted = setup.store.execution_registry.get("fixture", order.execution_id)
    moved = replace(admitted, lane=placement.MASTER, state="working", runtime_target={"host_id": "elsewhere"})
    setup.store.execution_registry.update("fixture", moved)
    with pytest.raises(SwarmError, match="runtime target expected"):
        setup.launcher.complete(order, ack)
