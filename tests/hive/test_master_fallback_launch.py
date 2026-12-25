from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.hive.test_controller_launch import begin_placed, write_hive
from tests.hive.test_controller_launch import setup as setup


def master(setup):
    from scripts.swarm.profile_choice import ProfileDecision

    setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    write_hive(setup, excluded=[], ui="yes")
    return {"id": "master"}


def test_master_selects_an_interactive_hive_without_controller_credentials(setup):
    from scripts.hive.launch import Selection
    from scripts.swarm.capacity import Account

    task = master(setup)
    setup.herdr._quota_accounts = []
    write_hive(setup, id="login", excluded=[], ui="yes", interactive={"claude": "native"}, slots=[])
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection)
    assert selected.account == Account("claude", "native", "room", 0, None, None, 1, kind="interactive")
    assert (selected.hive, selected.account.name, selected.route_kind) == ("login", "native", "interactive")
    setup.herdr.choose.assert_not_called()


def test_successor_replaces_saved_fallback_auth_with_the_best_login(setup):
    from scripts.swarm import tick

    master(setup)
    envelope = {
        "launch": {"profile": "master", "harness": "claude", "account": "account", "model": "opus", "effort": "high"}
    }
    setup.store.put_handoff(setup.config.slug, "master", "continue the master", "master@fixture", envelope)
    task = tick.primed(setup.store, setup.config.slug, "master@fixture", {"id": "master"})
    assert task["handoff_envelope"] == envelope
    assert "route_kind" not in task
    assert "hive" not in task
    assert setup.launcher.select(setup.config, "master", task).route_kind == "subscription"
    write_hive(setup, id="login", excluded=[], ui="yes", interactive={"claude": "native"}, slots=[])
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("login", "native", "interactive")


def test_master_admission_records_fallback_auth_and_ui_placement(setup):
    from scripts.swarm.tick import MASTER
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = master(setup)
    name = setup.store.next_name(setup.config.slug, MASTER)
    task.update(seat="master@fixture", controller_epoch=setup.held.epoch)
    request = SpawnRequest(setup.config, MASTER, name, task)
    selected = setup.launcher.select(setup.config, MASTER, task)
    admitted = setup.launcher.admit(request, selected)
    assert admitted.desired_route_kind == "interactive"
    assert admitted.profile_decision["master_placement"] == {"hive": "remote", "headless": False}
    stored = setup.store.execution_occupants(setup.config.slug)["master@fixture"]
    assert stored.desired_route_kind == "interactive"
    assert stored.profile_decision["master_placement"] == admitted.profile_decision["master_placement"]


def order_on_a_slot(
    setup: Any, monkeypatch: pytest.MonkeyPatch, cap: int, held: int, forced: bool
) -> tuple[Any, list[Any]]:
    """Place a front door master's start on a hive token slot with ``cap`` seats, ``held`` of them reserved."""
    from scripts.hive.launch import Selection
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = {**master(setup), "seat": "master@fixture", "forced": forced, "controller_epoch": setup.held.epoch}
    slot = {"harness": "claude", "account": "account", "kind": "subscription", "cap": cap}
    write_hive(setup, excluded=[], ui="yes", slots=[slot])
    for index in range(held):
        assert setup.launcher.slots.reserve("claude:account", f"held-{index}", 6, 300000)
    request = SpawnRequest(setup.config, "master", setup.store.next_name(setup.config.slug, "master"), task)
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection)
    sent: list[Any] = []
    monkeypatch.setattr(setup.launcher, "wait", lambda order: sent.append(order))
    return setup.launcher.start(request, selected, task), sent


@pytest.mark.feature("forced-master-slot-reservation")
@pytest.mark.parametrize(("cap", "held"), [(0, 0), (1, 1)], ids=["capped-at-zero", "every-seat-held"])
def test_a_forced_front_door_master_passes_a_refused_launch_slot_reservation(
    setup: Any, monkeypatch: pytest.MonkeyPatch, cap: int, held: int
) -> None:
    _, sent = order_on_a_slot(setup, monkeypatch, cap, held, True)
    assert [(order.slot, order.route_kind, order.hive) for order in sent] == [("account", "subscription", "remote")]
    assert setup.launcher.slots.acknowledge(sent[0].execution_id, "claude:account") is True
    assert setup.launcher.slots.counts() == {"claude:account": held + 1}


@pytest.mark.feature("forced-master-slot-reservation")
@pytest.mark.parametrize(("cap", "held"), [(0, 0), (1, 1)], ids=["capped-at-zero", "every-seat-held"])
def test_an_unforced_front_door_master_is_still_refused_at_a_full_launch_slot_reservation(
    setup: Any, monkeypatch: pytest.MonkeyPatch, cap: int, held: int
) -> None:
    from scripts.hive.launch import ACCOUNT_FULL
    from scripts.swarm_v2.runtime.base import Status

    outcome, sent = order_on_a_slot(setup, monkeypatch, cap, held, False)
    detail = f"{ACCOUNT_FULL}: account=claude:account sessions={held} cap={cap} five_left=80 week_left=80"
    assert (outcome.status, outcome.detail, sent) == (Status.UNAVAILABLE, detail, [])


@pytest.mark.parametrize("fallback", ["the task is pinned to remote", ""])
def test_an_acknowledged_and_ended_execution_keeps_its_placement_fallback(setup, fallback):
    from dataclasses import replace

    from scripts.hive import orders
    from scripts.swarm import lease
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = master(setup)
    name = setup.store.next_name(setup.config.slug, "eng")
    task.update(seat="eng@fixture", controller_epoch=setup.held.epoch)
    request = SpawnRequest(setup.config, "eng", name, task)
    selected = replace(setup.launcher.select(setup.config, "eng", task), fallback=fallback)
    admitted = setup.launcher.admit(request, selected)
    order = orders.Start(
        setup.config.slug,
        admitted.execution_id,
        admitted.generation,
        "master",
        "eng",
        "master",
        "account",
        "claude",
        "subscription",
        "prompt",
        setup.held.epoch,
        lease.now_ms(setup.store) + 60000,
        hive="remote",
    )
    ack = orders.Ack("live", {"host_id": "remote"}, execution={"profile_decision": {"validation": {"pid": 12}}})
    expected = {"validation": {"pid": 12}, **({"placement_fallback": fallback} if fallback else {})}
    acked = setup.launcher.record(admitted, order, ack)
    assert acked.profile_decision == expected
    registry = setup.store.execution_registry
    assert registry.get(setup.config.slug, admitted.execution_id).profile_decision == expected
    setup.launcher.end(acked, "done")
    ended = registry.get(setup.config.slug, admitted.execution_id)
    assert ended.state == "ended"
    assert ended.profile_decision == expected


def admit_after_starting_orphan(setup, offset, live=False):
    from types import SimpleNamespace

    from scripts.swarm.master_start import DEADLINE_MS
    from scripts.swarm.tick import MASTER
    from scripts.swarm_v2.runtime.base import SpawnRequest
    from tests.swarm.test_execution_retirement import starting_master

    task = master(setup)
    orphan = starting_master(setup.store, setup.config.slug)
    runtime = SimpleNamespace(live_names=lambda: {orphan.name} if live else set(), reported=lambda agent: False)
    setup.store.execution_registry.reconcile(setup.config.slug, runtime, 1 + DEADLINE_MS + offset)
    task.update(seat="master@fixture", controller_epoch=setup.held.epoch)
    request = SpawnRequest(setup.config, MASTER, setup.store.next_name(setup.config.slug, MASTER), task)
    return orphan, lambda: setup.launcher.admit(request, setup.launcher.select(setup.config, MASTER, task))


def test_master_admission_replaces_a_starting_orphan_past_its_startup_window(setup):
    orphan, admit = admit_after_starting_orphan(setup, 0)
    admitted = admit()
    assert (admitted.seat, admitted.generation) == (orphan.seat, orphan.generation + 1)
    assert setup.store.execution_occupants(setup.config.slug)[orphan.seat] == admitted


@pytest.mark.parametrize(("offset", "live"), [(-1, False), (0, True)])
def test_master_admission_is_refused_while_a_starting_orphan_is_in_its_window_or_live(setup, offset, live):
    from scripts.swarm.store import SwarmError

    orphan, admit = admit_after_starting_orphan(setup, offset, live)
    with pytest.raises(SwarmError, match="replacement does not match the current execution"):
        admit()
    assert setup.store.execution_occupants(setup.config.slug)[orphan.seat] == orphan


def test_controller_routes_an_unpinned_primary_master_through_hive_placement(setup):
    from scripts.swarm import controller
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    task = master(setup)
    fenced = controller.FencedRuntime(
        setup.store, setup.config.slug, setup.held, RoutedRuntime(setup.herdr, RuntimeRouter([])), "compose"
    )
    assert fenced.placement_refusal("master", {}) == ""
    assert fenced.placement_refusal("master", task) == ""
    assert fenced.runtime.router.placed_backend("master", task) == "hive"
    fenced.runtime.spawn = Mock(return_value="hive master")
    assert fenced.spawn(setup.config, "master", "name", task) == "hive master"
    fenced.runtime.spawn.assert_called_once_with(
        setup.config, "master", "name", {**task, "controller_epoch": setup.held.epoch}
    )


@pytest.mark.parametrize("login", [False, True])
def test_controller_keeps_only_the_workstation_login_master_off_hive_placement(setup, monkeypatch, login):
    from scripts import master_claude_login
    from scripts.swarm import controller
    from scripts.swarm_v2 import masters
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    monkeypatch.setattr(master_claude_login.hooks_config, "MASTER_CLAUDE_LOGIN", login)
    eligible = Mock(wraps=master_claude_login.enabled)
    monkeypatch.setattr(master_claude_login, "enabled", eligible)
    masters.MasterSeats(setup.store.redis).set_count(setup.config.slug, 3)
    task = master(setup)
    assert controller._master_seats(setup.store, setup.config.slug) == (
        frozenset({"master-2", "master-3"}) if login else frozenset({"master", "master-2", "master-3"})
    )
    assert eligible.call_args_list == [
        ((setup.config.slug, f"{seat}@{setup.config.slug}", "master", "claude"),)
        for seat in ("master", "master-2", "master-3")
    ]
    fenced = controller.FencedRuntime(
        setup.store, setup.config.slug, setup.held, RoutedRuntime(setup.herdr, RuntimeRouter([])), "compose"
    )
    assert fenced.runtime.router.placed_backend("master", task) == ("local" if login else "hive")
    assert fenced.runtime.router.placed_backend("master", {"id": "master-2"}) == "hive"
    assert fenced.runtime.router.placed_backend("master", {"id": "master-3"}) == "hive"
    assert fenced.runtime.router.placed_backend("master", {"id": "master-4"}) == "local"


@pytest.mark.feature("pod-controller-master-on-hive")
def test_a_controller_in_a_pod_places_the_login_front_door_on_a_hive(setup, monkeypatch):
    from scripts import master_claude_login
    from scripts.swarm import controller
    from scripts.swarm_v2 import masters
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    monkeypatch.setattr(master_claude_login.hooks_config, "MASTER_CLAUDE_LOGIN", True)
    monkeypatch.setenv(controller.POD_NAME, "agentihooks-swarm-controller-0")
    assert controller.POD_NAME == "AGENTIHOOKS_POD_NAME"
    masters.MasterSeats(setup.store.redis).set_count(setup.config.slug, 2)
    task = master(setup)
    assert controller._master_seats(setup.store, setup.config.slug) == frozenset({"master", "master-2"})
    fenced = controller.FencedRuntime(
        setup.store, setup.config.slug, setup.held, RoutedRuntime(setup.herdr, RuntimeRouter([])), "compose"
    )
    assert fenced.runtime.router.placed_backend("master", task) == "hive"
    monkeypatch.setenv(controller.POD_NAME, "")
    assert controller._master_seats(setup.store, setup.config.slug) == frozenset({"master-2"})


@pytest.mark.parametrize("route", ["interactive", "subscription", "api"])
def test_master_order_preserves_placement_health_through_the_consumer(setup, route):
    from types import SimpleNamespace

    from scripts.hive import launch, orders
    from scripts.swarm import tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    task = master(setup)
    if route == "interactive":
        write_hive(setup, excluded=[], ui="yes", interactive={"claude": "account"})
    elif route == "api":
        write_hive(setup, excluded=[], ui="yes", slots=[{"harness": "claude", "account": "account", "kind": "api"}])
    name = setup.store.next_name(setup.config.slug, "master")
    task.update(seat="master@fixture", controller_epoch=setup.held.epoch)
    runtime = Mock()
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        tick.Placed("pane", "claude", "account", profile="master", profile_decision={"validation": {"pid": 12}}),
    )
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    consumer = orders.Consumer(setup.store.redis, "remote", runtime)

    def consume(_):
        assert begin_placed(consumer) == 1

    setup.launcher.sleep = consume
    assert isinstance(setup.launcher, launch.HiveLaunch)
    outcome = setup.launcher.spawn(SpawnRequest(setup.config, "master", name, task))
    assert outcome.ok
    assert outcome.value.route_kind == route
    assert outcome.value.desired_route_kind == "interactive"
    assert outcome.value.profile_decision["master_placement"] == {"hive": "remote", "headless": False}
    assert outcome.value.execution.profile_decision == outcome.value.profile_decision
    assert outcome.value.execution.desired_route_kind == "interactive"


@pytest.mark.parametrize("lane", ["master", "eng"])
@pytest.mark.parametrize("route", ["subscription", "api", "interactive"])
def test_a_master_fallback_order_hands_its_route_to_the_runtime_unchanged(
    setup: Any, lane: str, route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from hooks import config as hooks_config
    from scripts.hive import orders
    from scripts.swarm import lease, tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    task = master(setup)
    monkeypatch.setattr(hooks_config, "MASTER_CLAUDE_LOGIN", True)
    write_hive(setup, excluded=[], ui="yes", interactive={"claude": "account"})
    name = setup.store.next_name(setup.config.slug, lane)
    task.update(seat=f"{lane}@fixture", controller_epoch=setup.held.epoch, route_kind=route)
    request = SpawnRequest(setup.store.config(setup.config.slug), lane, name, task)
    selected = setup.launcher.select(request.config, lane, task)
    admitted = setup.launcher.admit(request, selected)
    assert admitted.desired_route_kind == ""
    order = orders.Start(
        setup.config.slug,
        admitted.execution_id,
        admitted.generation,
        "master",
        lane,
        "master",
        "account",
        "claude",
        route,
        "prompt",
        setup.held.epoch,
        lease.now_ms(setup.store) + 60000,
    )
    runtime = Mock()
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        tick.Placed("pane", "claude", "account", profile="master", profile_decision={"validation": {"pid": 12}}),
    )
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    consumer = orders.Consumer(setup.store.redis, "remote", runtime)
    ack = consumer.launch(order, admitted, task)
    assert ack is not None
    assert ack.status == "live"
    sent = runtime.spawn.call_args.args[0]
    assert sent.config == replace(request.config, lanes={lane: {"agent": "claude", "role": "master"}})
    assert sent.task["route_kind"] == route
    assert sent.task["launch_assignment"]["account"] == "account"


@pytest.mark.parametrize("route", ["subscription", "api"])
def test_an_explicit_master_route_keeps_its_account_when_a_native_login_is_available(setup, route):
    task = master(setup)
    write_hive(setup, id="login", excluded=[], ui="yes", interactive={"claude": "native"}, slots=[])
    selected = setup.launcher.select(setup.config, "master", {**task, "route_kind": route})
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "account", route)
    assert selected.master_placement is None


@pytest.mark.parametrize("harness,state,sessions", [("claude", "full", 6), ("codex", "room", 0)])
def test_master_refuses_unavailable_or_foreign_accounts_and_records_its_wait_lane(setup, harness, state, sessions):
    from scripts.hive import placement, placement_waits
    from scripts.swarm.capacity import Account

    task = master(setup)
    setup.herdr._quota_accounts = [Account(harness, "account", state, sessions, 80, 80, 6)]
    expected = placement.Wait("no hive for master advertises a claude slot")
    assert setup.launcher.select(setup.config, "master", task) == expected
    found = placement_waits.read(setup.store, setup.config.slug)["master"]
    assert found["lane"] == "master"
    assert found["reason"] == expected.reason


def test_a_pinned_secondary_master_uses_hive_selection_before_its_original_router(setup):
    from scripts.swarm import controller
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    master(setup)
    fenced = controller.FencedRuntime(
        setup.store, setup.config.slug, setup.held, RoutedRuntime(setup.herdr, RuntimeRouter([])), "compose"
    )
    assert fenced.placement_refusal("master", {"id": "master-2", "hive": "remote"}) == ""


def test_master_matches_a_dashed_controller_key_to_the_hive_slot_it_names(setup):
    from scripts.swarm.capacity import Account

    task = master(setup)
    setup.herdr._quota_accounts = [Account("claude", "user-atmail-com", "OPEN", 0, 80, 80, 6)]
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        slots=[{"harness": "claude", "account": "user_atmail_com", "kind": "subscription", "cap": 6}],
    )
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.hive, selected.route_kind) == ("remote", "subscription")
    assert selected.account == Account("claude", "user_atmail_com", "OPEN", 0, 80, 80, 6)


@pytest.mark.parametrize(("slot", "cap"), [({"cap": 6}, 6), ({"cap": 0}, 0), ({}, 1)])
def test_master_on_a_hive_reserves_against_the_cap_that_hive_reports(setup, slot, cap):
    from scripts.swarm.capacity import Account

    task = master(setup)
    setup.herdr._quota_accounts = [Account("claude", "user-atmail-com", "OPEN", 0, None, None, 1)]
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        slots=[{"harness": "claude", "account": "user_atmail_com", "kind": "subscription", **slot}],
    )
    assert setup.launcher.select(setup.config, "master", task).account.cap == cap


def master_login_hive(setup):
    from scripts.swarm.capacity import Account

    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "room", 3, 80, 80, 6),
    ]
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        master_login={"claude": "login"},
        slots=[
            {"harness": "claude", "account": "account", "kind": "subscription", "cap": 6},
            {"harness": "claude", "account": "login", "kind": "subscription", "cap": 4},
        ],
    )


@pytest.mark.parametrize(
    ("seat", "expected"),
    [
        ("master@fixture", ("login", "master-login", None)),
        (None, ("login", "master-login", None)),
        ("master-2@fixture", ("account", "subscription", 6)),
    ],
)
def test_the_front_door_master_is_ordered_on_the_hive_master_login_account(setup, seat, expected):
    task = master(setup) if seat is None else {**master(setup), "seat": seat}
    master_login_hive(setup)
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.account.name, selected.route_kind, selected.account.cap) == expected


@pytest.mark.parametrize("status", ["revoked", "rejected", "allowed", "error"])
@pytest.mark.parametrize("front", [True, False])
def test_master_placement_skips_a_private_login_rejected_by_the_probe(setup, monkeypatch, status, front):
    from dataclasses import replace

    from scripts import claude_quota_balancer as balancer
    from scripts.hive import launch

    task = {**master(setup), "seat": "master@fixture" if front else "master-2@fixture"}
    master_login_hive(setup)
    write_hive(setup, id="fallback", master_login={}, excluded=[], ui="yes")
    result = replace(balancer.revoked_result("login", 100), provider_status=status)
    monkeypatch.setattr(balancer, "cached_observations", lambda **_: [(100, result)])
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, launch.Selection)
    if front and status not in ("revoked", "rejected"):
        assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "login", "master-login")
    else:
        assert (selected.hive, selected.account.name, selected.route_kind) == ("fallback", "account", "subscription")


def test_master_waits_when_its_only_private_login_probe_is_revoked(setup, monkeypatch):
    from scripts import claude_quota_balancer as balancer
    from scripts.hive import placement

    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(setup, excluded=[], ui="yes", master_login={"claude": "work-login"})
    result = balancer.revoked_result("work_login", 100)
    monkeypatch.setattr(balancer, "cached_observations", lambda **_: [(100, result)])
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait("no live hive takes master")


@pytest.mark.feature("hive-master-closed-account")
@pytest.mark.parametrize(("state", "expected"), [("CLOSED", "fallback"), ("OPEN", "remote")])
def test_the_front_door_master_skips_a_master_login_its_capacity_rows_mark_closed(
    setup: Any, state: str, expected: str
) -> None:
    from scripts.swarm.capacity import Account

    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(setup, id="fallback", master_login={}, excluded=[], ui="yes", prefer={"master": 9})
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", state, 0, 80, 1, 6 if state == "OPEN" else 0),
    ]
    selected = setup.launcher.select(setup.config, "master", task)
    assert selected.hive == expected
    assert selected.account.name == ("account" if state == "CLOSED" else "login")


@pytest.mark.feature("hive-master-closed-account")
@pytest.mark.parametrize(("harness", "chosen"), [("claude", "account"), ("codex", "native")])
def test_a_master_skips_a_native_login_whose_claude_account_is_closed(setup: Any, harness: str, chosen: str) -> None:
    from scripts.swarm.capacity import Account

    task = master(setup)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account(harness, "native", "CLOSED", 0, 80, 1, 0),
    ]
    write_hive(setup, id="login", excluded=[], ui="yes", interactive={"claude": "native"}, slots=[])
    assert setup.launcher.select(setup.config, "master", task).account.name == chosen


@pytest.mark.feature("forced-master-start")
def test_a_forced_master_takes_a_native_login_whose_claude_account_is_closed(setup: Any) -> None:
    from scripts.swarm.capacity import Account

    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "native", "CLOSED", 0, 80, 1, 0),
    ]
    write_hive(setup, id="login", excluded=[], ui="yes", interactive={"claude": "native"}, slots=[])
    selected = setup.launcher.select(setup.config, "master", {**master(setup), "forced": True})
    assert (selected.hive, selected.account.name, selected.route_kind) == ("login", "native", "interactive")


@pytest.mark.feature("forced-master-start")
def test_a_forced_master_order_hands_forced_to_the_hive_runtime(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from hooks import config as hooks_config
    from scripts.hive import orders
    from scripts.swarm import lease, tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    task: dict[str, Any] = {**master(setup), "seat": "master@fixture", "route_kind": "interactive", "forced": True}
    task["controller_epoch"] = setup.held.epoch
    monkeypatch.setattr(hooks_config, "MASTER_CLAUDE_LOGIN", True)
    write_hive(setup, excluded=[], ui="yes", interactive={"claude": "account"})
    name = setup.store.next_name(setup.config.slug, "master")
    request = SpawnRequest(setup.store.config(setup.config.slug), "master", name, task)
    admitted = setup.launcher.admit(request, setup.launcher.select(request.config, "master", task))
    order = orders.Start(
        setup.config.slug,
        admitted.execution_id,
        admitted.generation,
        "master",
        "master",
        "master",
        "account",
        "claude",
        "interactive",
        "prompt",
        setup.held.epoch,
        lease.now_ms(setup.store) + 60000,
    )
    runtime = Mock()
    placed = tick.Placed("pane", "claude", "account", profile="master", profile_decision={"validation": {"pid": 12}})
    runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, admitted, task)
    assert ack is not None
    assert ack.status == "live"
    assert runtime.spawn.call_args.args[0].task["forced"] is True


@pytest.mark.feature("forced-master-drained-slots")
@pytest.mark.parametrize(
    "row", [("CLOSED", 0, 80, 7, 0), ("CLOSED", 0, 3, 50, 0), ("CLOSED", 0, 80, 1, 0), ("OPEN", 6, 80, 80, 6)]
)
@pytest.mark.parametrize(
    ("forced", "expected"),
    [(True, ("remote", "account", "subscription")), (False, "no hive for master advertises a claude slot")],
)
def test_a_forced_front_door_master_takes_a_slot_without_a_free_seat_on_a_hive_without_a_login(
    setup: Any,
    monkeypatch: pytest.MonkeyPatch,
    row: tuple[str, int, float, float, int],
    forced: bool,
    expected: tuple[str, str, str] | str,
) -> None:
    from scripts.hive import placement
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    task = {**master(setup), "seat": "master@fixture", "forced": forced}
    setup.herdr._quota_accounts = [Account("claude", "account", *row)]
    selected = setup.launcher.select(setup.config, "master", task)
    placed = (
        selected.reason
        if isinstance(selected, placement.Wait)
        else (selected.hive, selected.account.name, selected.route_kind)
    )
    assert placed == expected


@pytest.mark.feature("forced-master-drained-slots")
def test_a_forced_front_door_master_takes_an_account_with_a_free_seat_before_a_drained_one(setup: Any) -> None:
    from scripts.swarm.capacity import Account

    task = {**master(setup), "seat": "master@fixture", "forced": True}
    slots = [{"harness": "claude", "account": name, "kind": "subscription"} for name in ("account", "spare")]
    write_hive(setup, excluded=[], ui="yes", slots=slots)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "CLOSED", 0, 80, 7, 0),
        Account("claude", "spare", "OPEN", 0, 80, 80, 6),
    ]
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "spare", "subscription")


@pytest.mark.feature("forced-master-drained-slots")
def test_a_forced_front_door_master_never_takes_a_claude_slot_on_another_harness_row(setup: Any) -> None:
    from scripts.hive import placement
    from scripts.swarm.capacity import Account

    task = {**master(setup), "seat": "master@fixture", "forced": True}
    setup.herdr._quota_accounts = [Account("codex", "account", "CLOSED", 0, None, 7, 0)]
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait(
        "no hive for master advertises a claude slot"
    )


@pytest.mark.feature("forced-master-drained-slots")
def test_a_forced_front_door_master_on_a_drained_account_gets_its_launch_order(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import session_bands
    from scripts.hive.launch import Selection
    from scripts.hive.orders import Start
    from scripts.swarm.capacity import Account
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = {**master(setup), "seat": "master@fixture", "forced": True, "controller_epoch": setup.held.epoch}
    advertised = session_bands.worker_cap(7, {})
    slot = {"harness": "claude", "account": "account", "kind": "subscription", "cap": advertised}
    write_hive(setup, excluded=[], ui="yes", slots=[slot])
    setup.herdr._quota_accounts = [Account("claude", "account", "CLOSED", 0, 80, 7, 0)]
    request = SpawnRequest(setup.config, "master", setup.store.next_name(setup.config.slug, "master"), task)
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection)
    sent: list[Start] = []
    monkeypatch.setattr(setup.launcher, "wait", lambda order: sent.append(order))
    setup.launcher.start(request, selected, task)
    assert [(order.slot, order.route_kind, order.hive) for order in sent] == [("account", "subscription", "remote")]


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize(("five", "week"), [(80, 7), (80, 10), (80, 2.5), (3, 50), (1.0, 50), (0, 50)])
def test_the_front_door_master_places_on_its_master_login_closed_only_by_the_worker_drain_floor(
    setup: Any, monkeypatch: pytest.MonkeyPatch, five: float, week: float
) -> None:
    from scripts.hive.launch import Selection
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "CLOSED" if week <= 10 else "OPEN", 0, five, week, 0 if week <= 10 else 6),
    ]
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, Selection)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "login", "master-login")


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize(
    ("five", "week", "reserve", "named"),
    [
        (80, 2.0, "2", "2% of its week"),
        (80, 1.4, "2", "1% of its week"),
        (80, 7.0, "8", "7% of its week"),
        (1.0, 2.0, "2", "2% of its week"),
    ],
)
def test_the_front_door_master_is_refused_at_the_master_floor_with_that_reason(
    setup: Any, monkeypatch: pytest.MonkeyPatch, five: float, week: float, reserve: str, named: str
) -> None:
    from scripts.hive import placement
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, reserve)
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "CLOSED", 0, five, week, 0),
        Account("claude", "spare", "OPEN", 0, 80, 1, 6),
        Account("claude", "other", "CLOSED", 0, 80, 1, 0),
        Account("codex", "login", "CLOSED", 0, None, 1, 0),
    ]
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait(
        f"no hive for master advertises a claude slot; login is at the master floor with {named} left"
    )


@pytest.mark.feature("hive-front-door-master-floor")
def test_a_master_wait_other_than_a_missing_claude_slot_names_no_master_floor(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import placement
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(setup, excluded=[], ui="yes", master_login={"claude": "login"}, repos=[])
    setup.herdr._quota_accounts = [Account("claude", "login", "CLOSED", 0, 80, 1, 0)]
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait(
        "no hive for master lists the repo agentihooks"
    )


@pytest.mark.feature("master-floor-agrees-with-handoff-week-line")
def test_the_front_door_master_is_refused_at_the_master_floor_when_the_handoff_line_is_tighter(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config as hooks_config
    from scripts.hive import placement
    from scripts.swarm.capacity import Account

    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "CLOSED", 0, 80, 3.0, 0),
        Account("claude", "spare", "OPEN", 0, 80, 1, 6),
        Account("claude", "other", "CLOSED", 0, 80, 1, 0),
        Account("codex", "login", "CLOSED", 0, None, 1, 0),
    ]
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait(
        "no hive for master advertises a claude slot; login is at the master floor with 3% of its week left"
    )


@pytest.mark.feature("hive-front-door-master-floor")
def test_master_fill_checks_a_seat_two_master_against_its_own_seat_not_the_front_door(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm import controller
    from scripts.swarm.capacity import Account
    from scripts.swarm_v2 import master_fill
    from scripts.swarm_v2.masters import MasterSeats
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    monkeypatch.setattr(controller, "_workstation_herdr", lambda memo=None: False)
    master(setup)
    MasterSeats(setup.store.redis).set_count(setup.config.slug, 2)
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        master_login={"claude": "login"},
        slots=[{"harness": "claude", "account": "login", "kind": "subscription", "cap": 4}],
    )
    setup.herdr._quota_accounts = [Account("claude", "login", "CLOSED", 0, 80, 7, 0)]
    routed = RoutedRuntime(setup.herdr, RuntimeRouter([]))
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, routed, "compose")
    actions = master_fill.run(setup.config.slug, setup.config, setup.store, fenced, {}, 1)
    assert actions == ["the workstation hive spawns master work: no hive for master advertises a claude slot"]


@pytest.mark.feature("hive-front-door-master-floor")
def test_the_distributed_controller_admits_the_front_door_master_on_a_login_its_fleet_rows_drain(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm import controller, lease
    from scripts.swarm_v2 import quota
    from scripts.swarm_v2.kubernetes import approved
    from scripts.swarm_v2.runtime.base import RuntimeRouter
    from scripts.swarm_v2.runtime.routed import RoutedRuntime

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    monkeypatch.setattr(controller, "_workstation_herdr", lambda memo=None: False)
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    now = lease.now_ms(setup.store)
    observations = quota.QuotaObservations(setup.store, setup.config.slug, Mock(), clock=lambda: now)
    observation = quota.Observation(
        "login", "claude", "exe-" + "0" * 32, 1, now, "allowed", 10.0, 93.0, now // 1000 + 3600, now // 1000 + 172800
    )
    setup.store.redis.hset(quota.latest_key("claude"), "login", quota.encode(observation))
    fleet = approved.FleetAccounts(approved.AccountRoute(lambda: frozenset({"login"}), observations, dict, "claude"), 6)
    assert [(row.state, row.cap, row.week_left) for row in fleet({}, now / 1000, False)] == [("CLOSED", 0, 7.0)]
    setup.herdr._quota_accounts = None
    setup.herdr.quota_accounts = lambda environ, at, refresh: fleet({}, at, refresh)
    routed = RoutedRuntime(setup.herdr, RuntimeRouter([]))
    fenced = controller.FencedRuntime(setup.store, setup.config.slug, setup.held, routed, "distributed")
    assert fenced.placement_refusal("master", task) == ""
    selected = fenced.runtime.hive_launch.select(setup.config, "master", task)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "login", "master-login")


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize("week", [80, None])
def test_the_front_door_master_keeps_a_login_closed_for_a_reason_the_drain_floor_does_not_explain(
    setup: Any, monkeypatch: pytest.MonkeyPatch, week: float | None
) -> None:
    from scripts.hive import placement
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "CLOSED", 0, 80, week, 0),
    ]
    assert setup.launcher.select(setup.config, "master", task) == placement.Wait(
        "no hive for master advertises a claude slot"
    )


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize(
    ("spare", "expected"),
    [
        (True, ("remote", "account", "subscription")),
        (False, "no hive for master advertises a claude slot"),
    ],
)
def test_a_master_off_the_front_door_never_takes_a_slot_on_a_login_the_worker_drain_floor_closed(
    setup: Any, monkeypatch: pytest.MonkeyPatch, spare: bool, expected: tuple[str, str, str] | str
) -> None:
    from scripts.hive import placement
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    task = {**master(setup), "seat": "master-2@fixture"}
    master_login_hive(setup)
    drained = Account("claude", "login", "CLOSED", 0, 80, 7, 0)
    setup.herdr._quota_accounts = [Account("claude", "account", "room", 0, 80, 80, 6), drained] if spare else [drained]
    selected = setup.launcher.select(setup.config, "master", task)
    placed = (
        selected.reason
        if isinstance(selected, placement.Wait)
        else (selected.hive, selected.account.name, selected.route_kind)
    )
    assert placed == expected


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize(
    ("harness", "week", "closed"),
    [
        pytest.param("claude", 8, False, id="claude-False"),
        pytest.param("codex", 50, True, id="codex-True"),
        pytest.param("claude", 50, True, id="claude-True"),
        pytest.param("codex", 8, False, id="codex-False"),
    ],
)
def test_a_master_reads_the_worker_drain_rule_of_the_row_harness(
    monkeypatch: pytest.MonkeyPatch, harness: str, week: float, closed: bool
) -> None:
    from scripts.hive import launch
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from scripts.swarm.capacity import Account

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    assert launch._master_closed(Account(harness, "login", "CLOSED", 0, 3, week, 0)) is closed


@pytest.mark.parametrize("login", [{}, {"claude": ""}])
def test_a_rejected_account_does_not_remove_a_hive_without_a_private_login(setup, monkeypatch, login):
    from scripts import claude_quota_balancer as balancer
    from scripts.hive import launch

    task = {**master(setup), "seat": "master@fixture"}
    hives = setup.launcher.hives()
    hives[0]["master_login"] = login
    monkeypatch.setattr(setup.launcher, "hives", lambda: hives)
    result = balancer.revoked_result("XXXX", 100)
    monkeypatch.setattr(balancer, "cached_observations", lambda **_: [(100, result)])
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, launch.Selection)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", "account", "subscription")


def test_a_master_login_without_a_hive_slot_holds_no_account_cap(setup):
    from scripts.swarm.capacity import Account

    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        master_login={"claude": "login"},
        slots=[{"harness": "claude", "account": "account", "kind": "subscription", "cap": 6}],
    )
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.account.name, selected.route_kind, selected.account.cap) == ("login", "master-login", None)
    assert selected.account == Account("claude", "login", "room", 0, None, None, kind="master-login")


@pytest.mark.feature("master-interactive-login-without-front-gate")
def test_a_secondary_master_on_a_native_login_hive_is_ordered_on_a_subscription_slot(setup: Any) -> None:
    task = {**master(setup), "seat": "master-2@fixture"}
    master_login_hive(setup)
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        interactive={"claude": "login"},
        master_login={"claude": "login"},
        slots=[{"harness": "claude", "account": "login", "kind": "subscription", "cap": 4}],
    )
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.account.name, selected.route_kind, selected.account.cap) == ("login", "subscription", 4)


def test_a_front_door_master_on_a_native_hive_reserves_one_launch_while_another_hive_has_a_master_login(setup):
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(setup, excluded=["master"], master_login={"claude": "login"})
    write_hive(
        setup,
        id="desk",
        excluded=[],
        ui="yes",
        interactive={"claude": "native"},
        slots=[{"harness": "claude", "account": "native", "kind": "subscription", "cap": 4}],
    )
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.hive, selected.account.name, selected.route_kind, selected.account.cap) == (
        "desk",
        "native",
        "interactive",
        1,
    )


def test_a_front_door_successor_on_a_master_login_hive_starts_on_its_first_order(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from types import SimpleNamespace

    from scripts import master_claude_login
    from scripts.hive import orders
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm import tick
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    task = master(setup)
    master_login_hive(setup)
    name = setup.store.next_name(setup.config.slug, "master")
    task.update(seat="master@fixture", controller_epoch=setup.held.epoch)
    runtime = Mock()
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.OK,
        "local",
        tick.Placed("pane", "claude", "login", profile="master", profile_decision={"validation": {"pid": 12}}),
    )
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    consumer = orders.Consumer(setup.store.redis, "remote", runtime)

    def consume(_):
        assert begin_placed(consumer) == 1

    setup.launcher.sleep = consume
    outcome = setup.launcher.spawn(SpawnRequest(setup.config, "master", name, task))
    assert outcome.ok, outcome.detail
    assert (outcome.value.account, outcome.value.route_kind) == ("login", "master-login")
    runtime.terminate.assert_not_called()
    assert LaunchSlots(setup.store.redis).counts() == {}
    raw = setup.store.redis.hget(setup.store.key(setup.config.slug, "controller-starts"), "master")
    order = orders.Start(**json.loads(raw))
    assert (order.slot, order.route_kind) == ("login", "master-login")


def headless_front_door_order(setup, route=""):
    from scripts.hive import orders
    from scripts.swarm import lease
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = {**master(setup), "seat": "master@fixture", "controller_epoch": setup.held.epoch}
    master_login_hive(setup)
    write_hive(setup, ui="no", excluded=[], master_login={"claude": "login"})
    request = SpawnRequest(setup.config, "master", setup.store.next_name(setup.config.slug, "master"), task)
    admitted = setup.launcher.admit(request, setup.launcher.select(setup.config, "master", task))
    order = orders.Start(
        setup.config.slug,
        admitted.execution_id,
        admitted.generation,
        "master",
        "master",
        "master",
        "login",
        "claude",
        route or admitted.route_kind,
        "prompt",
        setup.held.epoch,
        lease.now_ms(setup.store) + 60000,
    )
    return order, admitted, task


@pytest.mark.parametrize("route", ["", "subscription"])
@pytest.mark.parametrize(
    ("enabled", "reason"),
    [
        (False, "the master claude ai login is off on this hive: set AGENTIHOOKS_MASTER_CLAUDE_LOGIN=true"),
        ("true", "the master claude ai login is off on this hive: set AGENTIHOOKS_MASTER_CLAUDE_LOGIN=true"),
    ],
)
def test_a_headless_hive_with_master_login_disabled_refuses_the_front_door_launch(
    setup: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool | str, reason: str, route: str
) -> None:
    from hooks import config as hooks_config
    from scripts.hive import orders

    monkeypatch.setattr(hooks_config, "MASTER_CLAUDE_LOGIN", enabled)
    monkeypatch.setattr(hooks_config, "AGENTIHOOKS_HOME", tmp_path / "home")
    order, admitted, task = headless_front_door_order(setup, route)
    runtime = Mock()
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, admitted, task)
    assert ack is not None
    assert (ack.status, ack.target, ack.failure) == ("failed", {}, reason)
    runtime.spawn.assert_not_called()


def test_a_headless_hive_with_a_usable_master_login_takes_the_front_door_launch(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_claude_login
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    order, admitted, task = headless_front_door_order(setup)
    runtime = Mock()
    runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="spawned")
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, admitted, task)
    assert ack is not None
    assert ack.failure == "unavailable: spawned"
    runtime.spawn.assert_called_once()


def test_empty_native_sessions_reach_front_door_recovery(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import master_claude_login
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login.hooks_config, "MASTER_CLAUDE_LOGIN", True)
    monkeypatch.setattr(master_claude_login, "logins", lambda: {})
    order, admitted, task = headless_front_door_order(setup)
    runtime = Mock()
    runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="recovery reached")
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, admitted, task)
    assert ack is not None
    assert ack.failure == "unavailable: recovery reached"
    runtime.spawn.assert_called_once()


def test_empty_native_inventory_is_selected_as_private_recovery(setup):
    task = {**master(setup), "seat": "master@fixture"}
    master_login_hive(setup)
    write_hive(setup, excluded=[], master_login={}, master_login_enabled="yes")
    selected = setup.launcher.select(setup.config, "master", task)
    assert selected.route_kind == "master-login"
    assert selected.account.name == ""
    assert selected.account.cap is None


def test_native_master_fallback_account_is_recorded_canonically(setup):
    from dataclasses import replace
    from types import SimpleNamespace

    from scripts.hive.orders import Ack, launch_target

    order, admitted, task = headless_front_door_order(setup)
    order = replace(order, hive="remote")
    target = {"host_id": "remote", **launch_target(12, "fixture", {12: SimpleNamespace(start_time=34)})}
    ack = Ack(
        "live",
        target,
        execution={
            "account": "token-account",
            "placement": "fallback",
            "profile_decision": {"validation": {"account": "token-account"}},
        },
    )
    live = setup.launcher.record(admitted, order, ack)
    assert live.account == "token-account"
    assert setup.store.execution_registry.get(order.slug, admitted.execution_id).account == "token-account"


@pytest.mark.feature("master-route-placement-fallback")
def test_a_native_master_token_fallback_records_its_fallback_placement(setup):
    from dataclasses import replace
    from types import SimpleNamespace
    from typing import Any, cast

    from scripts.hive.orders import Ack, launch_target

    order, admitted, task = headless_front_door_order(setup)
    order = replace(order, hive="remote")
    table = cast(Any, {12: SimpleNamespace(start_time=34)})
    target = {"host_id": "remote", **launch_target(12, "fixture", table)}
    execution = {
        "account": "token-account",
        "placement": "fallback",
        "profile_decision": {"validation": {"account": "token-account"}},
    }
    live = setup.launcher.record(admitted, order, Ack("live", target, execution=execution))
    stored = setup.store.execution_registry.get(order.slug, admitted.execution_id)
    assert (live.route_kind, live.placement, stored.placement) == ("master-login", "fallback", "fallback")


def test_non_native_ack_cannot_replace_the_recorded_account(setup):
    from dataclasses import replace

    from scripts.hive.orders import Ack
    from scripts.swarm.store import SwarmError

    order, admitted, task = headless_front_door_order(setup)
    order = replace(order, hive="remote", route_kind="subscription")
    ack = Ack(
        "live",
        {"host_id": "remote"},
        execution={
            "account": "other",
            "placement": "fallback",
            "profile_decision": {"validation": {"account": "other"}},
        },
    )
    with pytest.raises(SwarmError) as refused:
        setup.launcher.record(admitted, order, ack)
    assert str(refused.value) == (
        "hive launch acknowledgement does not match the live execution: "
        f"ack account expected {admitted.account!r}, got 'other'"
    )
    assert setup.store.execution_registry.get(order.slug, admitted.execution_id).account == admitted.account


def test_master_browser_wait_fits_the_launch_order_lifetime(setup, monkeypatch):
    from scripts import master_login_chain as chain
    from scripts.swarm import lease
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = {**master(setup), "seat": "master@fixture", "controller_epoch": setup.held.epoch}
    master_login_hive(setup)
    request = SpawnRequest(setup.config, "master", setup.store.next_name(setup.config.slug, "master"), task)
    selected = setup.launcher.select(setup.config, "master", task)
    captured = []
    monkeypatch.setattr(setup.launcher, "wait", lambda order: captured.append(order))
    setup.launcher.start(request, selected, task)
    order = captured[0]
    assert order.expires_at - lease.now_ms(setup.store) >= chain.BUDGET.order_ttl_ms - 1000
    assert setup.store.redis.pttl(order.prompt_ref) >= chain.BUDGET.order_ttl_ms - 1000


@pytest.mark.parametrize(("route", "failure"), [("subscription", "unavailable: spawned"), ("", "refused")])
def test_a_ui_hive_checks_the_master_login_only_for_a_master_login_order(
    setup: Any, monkeypatch: pytest.MonkeyPatch, route: str, failure: str
) -> None:
    from scripts import master_claude_login
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "refused")
    order, admitted, task = headless_front_door_order(setup, route)
    write_hive(setup, ui="yes")
    runtime = Mock()
    runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="spawned")
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, admitted, task)
    assert ack is not None
    assert ack.failure == failure
    assert runtime.spawn.called is (failure != "refused")


def test_a_headless_hive_takes_a_secondary_master_without_the_master_login_check(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from scripts import master_claude_login
    from scripts.hive import orders
    from scripts.swarm_v2.runtime.base import Outcome, Status

    monkeypatch.setattr(master_claude_login, "unusable", lambda: "refused")
    order, admitted, task = headless_front_door_order(setup, "subscription")
    runtime = Mock()
    runtime.spawn.return_value = Outcome("spawn", Status.UNAVAILABLE, "local", detail="spawned")
    secondary = replace(admitted, seat="master-2@fixture")
    ack = orders.Consumer(setup.store.redis, "remote", runtime).launch(order, secondary, task)
    assert ack is not None
    assert ack.failure == "unavailable: spawned"


@pytest.mark.feature("hive-master-refused-account-retry")
def test_a_front_door_master_retry_leaves_a_full_native_login_for_a_subscription_slot(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from scripts.hive import launch
    from scripts.swarm_v2.runtime.base import SpawnRequest

    task = {**master(setup), "seat": "master@fixture", "controller_epoch": setup.held.epoch}
    write_hive(
        setup,
        excluded=[],
        ui="yes",
        interactive={"claude": "native"},
        slots=[{"harness": "claude", "account": "account", "kind": "subscription", "cap": 6}],
    )
    assert setup.launcher.slots.reserve("claude:native", "lead", 1, 300000)
    reselect = setup.launcher._reselect
    tries: list[frozenset[str]] = []

    def bounded(request: SpawnRequest, accounts: frozenset[str]) -> Any:
        tries.append(accounts)
        if len(tries) > 2:
            pytest.fail(f"the retry chose a refused account again: {tries}")
        return reselect(request, accounts)

    monkeypatch.setattr(setup.launcher, "_reselect", bounded)
    monkeypatch.setattr(setup.launcher, "wait", lambda order: "pending")
    request = SpawnRequest(setup.config, "master", setup.store.next_name(setup.config.slug, "master"), task)
    assert setup.launcher.spawn(request) == "pending"
    assert tries == [frozenset({"claude:native"})]
    order = setup.launcher.start_for("master")
    assert (order.slot, order.route_kind) == ("account", "subscription")
    records = sorted(setup.store.execution_registry.records("fixture"), key=lambda record: record.generation)
    assert [(record.account, record.state) for record in records] == [("native", "ended"), ("account", "launching")]
    ending = setup.store.redis.hget(setup.store.key("fixture", launch.ENDINGS), records[0].execution_id)
    assert json.loads(ending)["reason"] == (
        "account reservation is full: account=claude:native sessions=1 cap=1 five_left=None week_left=None"
    )
