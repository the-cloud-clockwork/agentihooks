"""Where a recovered master may start: past a draining listed hive, beside its master, and only on a claude ai login."""

from dataclasses import replace
from typing import Any

import pytest

from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive
from tests.hive.test_master_hive_list import front_door, listed, root, vm_with_master_swarms


@pytest.mark.feature("master-hive-failover")
def test_a_draining_listed_hive_yields_to_the_next_open_one(setup: Any) -> None:
    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, draining="yes")
    assert setup.launcher.select(listed(setup, "root", "vm"), "master", task).hive == "vm"


@pytest.mark.feature("master-hive-failover")
def test_a_draining_only_listed_hive_still_makes_the_master_wait(setup: Any) -> None:
    from scripts.hive import placement

    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, draining="yes")
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert selected == placement.Wait("no live hive takes master")


@pytest.mark.feature("master-hive-failover")
def test_a_slave_follows_its_master_to_a_later_listed_hive(setup: Any) -> None:
    config = listed(setup, "root", "vm")
    root(setup)
    vm_with_master_swarms(setup)
    hosts, waiting = setup.launcher._placeable(
        config, "slave", {"id": "slave", "hive": "vm"}, setup.hive["heartbeat_at"]
    )
    assert (waiting, [hive["id"] for hive in hosts]) == (None, ["vm"])
    hosts, _ = setup.launcher._placeable(config, "master", {"id": "master", "hive": "vm"}, setup.hive["heartbeat_at"])
    assert [hive["id"] for hive in hosts] == ["root"]


@pytest.mark.feature("master-hive-failover")
def test_a_recovered_front_door_waits_by_name_when_no_hive_holds_a_login(setup: Any) -> None:
    from scripts.hive import placement
    from scripts.swarm import seat_spawn
    from scripts.swarm.tick import SpawnError

    task = {**front_door(setup), "login_only": True}
    root(setup, master_login={}, master_login_enabled="yes")
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert selected == placement.Wait(placement.NO_MASTER_LOGIN)
    assert seat_spawn.room_refused(SpawnError(selected.reason))


@pytest.mark.feature("master-hive-failover")
def test_a_recovered_front_door_passes_a_hive_without_a_login_for_one_that_holds_it(setup: Any) -> None:
    task = {**front_door(setup), "login_only": True}
    root(setup, master_login={}, master_login_enabled="yes")
    write_hive(setup, id="remote", excluded=["master"])
    write_hive(setup, id="cluster", ui="no", excluded=[], master_login={"claude": "login"}, slots=[])
    selected = setup.launcher.select(setup.config, "master", task)
    assert (selected.hive, selected.route_kind, selected.account.name) == ("cluster", "master-login", "login")


@pytest.mark.feature("master-hive-failover")
def test_a_recovered_front_door_passes_a_listed_hive_without_a_login(setup: Any) -> None:
    root(setup, master_login={}, master_login_enabled="yes")
    vm_with_master_swarms(setup)
    config, task = listed(setup, "root", "vm"), front_door(setup)
    assert setup.launcher.select(config, "master", {**task, "login_only": True}).hive == "vm"
    assert setup.launcher.select(config, "master", task).hive == "vm"


@pytest.mark.feature("master-hive-failover")
def test_a_forced_start_keeps_its_way_past_a_missing_login(setup: Any) -> None:
    from scripts.hive import placement

    task = {**front_door(setup), "login_only": True, "forced": True}
    root(setup, master_login={}, master_login_enabled="yes")
    assert not isinstance(setup.launcher.select(listed(setup, "root"), "master", task), placement.Wait)


@pytest.mark.feature("master-hive-failover")
def test_a_recovered_front_door_opens_remote_control_on_its_new_hive(setup: Any, monkeypatch: Any) -> None:
    from scripts.swarm import remote_control

    monkeypatch.setattr(remote_control, "name_prefix", lambda: "vm")
    vm_with_master_swarms(setup)
    root(setup, heartbeat_at=1)
    task = {**front_door(setup), "login_only": True}
    selected = setup.launcher.select(replace(setup.config, master_hives=["root", "vm"]), "master", task)
    assert (selected.hive, selected.route_kind) == ("vm", "master-login")
    decided = remote_control.decision("master", "claude", "interactive", setup.config.slug, True, "")
    assert remote_control.arguments(decided) == [
        "--remote-control",
        decided["detail"],
        "--remote-control-session-name-prefix",
        "vm",
    ]
