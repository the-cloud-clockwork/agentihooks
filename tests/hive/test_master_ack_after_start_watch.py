"""A hive master marked working by the start watch on its own hook beat still completes its acknowledgement."""

from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from tests.hive.test_controller_launch import begin_placed
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_master_fallback_launch import signed_in

if TYPE_CHECKING:
    from scripts.swarm_v2.runtime.base import Outcome


def launch_master(setup: SimpleNamespace) -> "Outcome":
    from scripts.hive import orders
    from scripts.swarm import idle, lease, master_start, tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    slug = setup.config.slug
    task = signed_in(setup)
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
        assert begin_placed(consumer) == 1

    setup.launcher.sleep = consume
    return setup.launcher.spawn(SpawnRequest(setup.config, "master", name, task))


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_master_the_start_watch_marked_working_before_its_ack_completes(setup: SimpleNamespace) -> None:
    outcome = launch_master(setup)
    assert outcome.ok
    slug = setup.config.slug
    target = {"host_id": "remote", "process_namespace": "namespace", "pid": 12, "pid_start": 34}
    stored = setup.store.execution_registry.get(slug, outcome.value.execution.execution_id)
    assert (stored.state, stored.runtime_target, stored.pane_id) == ("working", target, "pane")
    assert outcome.value.execution == stored


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_worker_marked_working_before_its_ack_completes_too(setup: SimpleNamespace) -> None:
    from dataclasses import replace

    from tests.hive.test_controller_launch import live_order

    _, order, ack = live_order(setup)
    admitted = setup.store.execution_registry.get("fixture", order.execution_id)
    setup.store.execution_registry.update("fixture", replace(admitted, state="working"))
    assert setup.launcher.complete(order, ack).ok
    stored = setup.store.execution_registry.get("fixture", order.execution_id)
    assert (stored.state, stored.runtime_target["pid"], stored.pane_id) == ("working", 12, "pane")


@pytest.mark.feature("hive-master-ack-after-start-watch")
def test_a_working_master_acknowledged_for_another_host_is_still_refused(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from scripts.hive.orders import Ack, Start
    from scripts.swarm.store import SwarmError

    completed = setup.launcher.complete

    def elsewhere(order: Start, ack: Ack) -> "Outcome":
        return completed(replace(order, hive="elsewhere"), ack)

    monkeypatch.setattr(setup.launcher, "complete", elsewhere)
    with pytest.raises(SwarmError, match="runtime target expected"):
        launch_master(setup)
