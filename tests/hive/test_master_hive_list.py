"""Master hive list: hive launch selection keeps every master on the first live listed hive."""

from dataclasses import replace
from typing import Any

import pytest

from tests.hive.test_controller_launch import publish_room, write_hive
from tests.hive.test_controller_launch import setup as setup

LOGIN_SLOT = {"harness": "claude", "account": "account", "kind": "subscription", "cap": 6}


def front_door(setup: Any) -> dict[str, Any]:
    from scripts.swarm.capacity import Account
    from scripts.swarm.profile_choice import ProfileDecision

    setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "room", 0, 80, 80, 6),
    ]
    return {"id": "master", "seat": "master@fixture"}


def vm_with_master_swarms(setup: Any) -> None:
    write_hive(
        setup,
        id="vm",
        ui="yes",
        excluded=["master"],
        master_swarms=[setup.config.slug],
        master_login={"claude": "login"},
        prefer={"master": 9},
        slots=[LOGIN_SLOT],
    )


def root(setup: Any, **fields: Any) -> None:
    hive = {"id": "root", "ui": "yes", "excluded": [], "master_login": {"claude": "login"}, "slots": [LOGIN_SLOT]}
    write_hive(setup, **{**hive, **fields})


def listed(setup: Any, *hives: str) -> Any:
    return replace(setup.config, master_hives=list(hives))


@pytest.mark.feature("master-hive-list-selector")
def test_a_listed_live_root_takes_the_master_over_a_preferred_vm(setup: Any) -> None:
    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, prefer={"master": 0})
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert selected.hive == "root"


@pytest.mark.feature("master-hive-list-selector")
def test_the_first_live_hive_in_list_order_wins(setup: Any) -> None:
    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup)
    assert setup.launcher.select(listed(setup, "vm", "root"), "master", task).hive == "vm"
    assert setup.launcher.select(listed(setup, "root", "vm"), "master", task).hive == "root"


@pytest.mark.feature("master-hive-list-selector")
def test_a_listed_root_that_is_not_live_makes_the_master_wait_instead_of_spilling(setup: Any) -> None:
    from scripts.hive import placement

    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, heartbeat_at=1)
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert selected == placement.Wait("no listed master hive is live: root")


@pytest.mark.feature("master-hive-list-selector")
def test_a_missing_listed_hive_makes_the_master_wait(setup: Any) -> None:
    from scripts.hive import placement

    task = front_door(setup)
    vm_with_master_swarms(setup)
    selected = setup.launcher.select(listed(setup, "root", "spare"), "master", task)
    assert selected == placement.Wait("no listed master hive is live: root, spare")


@pytest.mark.feature("master-hive-list-selector")
def test_a_live_root_without_an_open_master_login_waits_on_root(setup: Any) -> None:
    from scripts.hive import placement, placement_waits
    from scripts.swarm.capacity import Account

    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, slots=[])
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "CLOSED", 0, 80, 1, 0),
    ]
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert isinstance(selected, placement.Wait)
    wait = placement_waits.read(setup.store, setup.config.slug)["master"]
    assert (wait["lane"], wait["reason"]) == ("master", selected.reason)


@pytest.mark.feature("master-hive-list-selector")
def test_an_explicit_route_stays_on_the_listed_hive(setup: Any) -> None:
    task = {**front_door(setup), "route_kind": "subscription"}
    vm_with_master_swarms(setup)
    root(setup, prefer={"master": 9})
    write_hive(setup, id="vm", prefer={"master": 0}, ui="yes", excluded=[], slots=[LOGIN_SLOT])
    selected = setup.launcher.select(listed(setup, "root"), "master", task)
    assert selected.hive == "root"


@pytest.mark.feature("master-hive-list-selector")
def test_an_account_retry_that_excludes_the_listed_hive_waits_instead_of_reselecting_the_vm(setup: Any) -> None:
    from scripts.hive import placement

    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup)
    selected = setup.launcher._select(listed(setup, "root"), "master", task, excluded={"root"})
    assert isinstance(selected, placement.Wait)


@pytest.mark.feature("master-hive-list-selector")
def test_a_successor_pinned_to_an_unlisted_hive_waits(setup: Any) -> None:
    from scripts.hive import placement

    task = {**front_door(setup), "hive": "vm"}
    vm_with_master_swarms(setup)
    root(setup)
    assert isinstance(setup.launcher.select(listed(setup, "root"), "master", task), placement.Wait)


@pytest.mark.feature("master-hive-list-selector")
def test_the_second_master_seat_also_stays_on_the_listed_hive(setup: Any) -> None:
    task = {**front_door(setup), "seat": "master-2@fixture"}
    vm_with_master_swarms(setup)
    root(setup, interactive={"claude": "native"})
    write_hive(setup, id="vm", interactive={"claude": "native"}, prefer={"master": 0})
    assert setup.launcher.select(listed(setup, "root"), "master", task).hive == "root"


@pytest.mark.feature("master-hive-list-selector")
def test_every_master_seat_takes_the_first_listed_hive(setup: Any) -> None:
    front, second = front_door(setup), {"id": "master-2", "seat": "master-2@fixture"}
    vm_with_master_swarms(setup)
    root(setup, prefer={"master": 0})
    for names in (("root", "vm"), ("vm", "root")):
        config = listed(setup, *names)
        assert [setup.launcher.select(config, "master", task).hive for task in (front, second)] == [names[0]] * 2


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize("gone", [{"heartbeat_at": 1}, {"draining": "yes"}])
def test_a_numbered_master_takes_the_next_hive_when_the_first_is_not_open(setup: Any, gone: dict[str, Any]) -> None:
    front_door(setup)
    vm_with_master_swarms(setup)
    write_hive(setup, id="vm", **gone)
    root(setup)
    task = {"id": "master-2", "seat": "master-2@fixture"}
    assert setup.launcher.select(listed(setup, "vm", "root"), "master", task).hive == "root"


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize(("gone", "chosen"), [("", "one"), ("one", "two"), ("two", "one"), ("three", "one")])
def test_the_first_listed_hive_that_beats_is_chosen_whichever_is_silent(gone: str, chosen: str) -> None:
    from scripts.hive import placement, registry

    now = 10_000_000
    names = ["one", "two", "three"]
    hives = [{**registry._default(name, "no"), "heartbeat_at": 1 if name == gone else now} for name in names]
    found = placement.master_hosts(hives, names, now)
    assert isinstance(found, list)
    assert [hive["id"] for hive in found] == [chosen]


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize(
    ("rooms", "draining", "chosen"),
    [
        ({"one": 1, "two": 9}, "", "one"),
        ({"one": 0, "two": 1}, "", "two"),
        ({"one": -2, "two": 0, "three": 1}, "", "three"),
        ({"one": 0, "two": 0, "three": 0}, "", "one"),
        ({"one": 0, "two": 0, "three": 0}, "one", "two"),
        ({"one": 0, "two": 5}, "two", "three"),
        ({"two": 9}, "", "one"),
    ],
)
def test_a_listed_hive_with_no_memory_left_passes_the_master_on_and_no_seat_stays_empty(
    rooms: dict[str, int], draining: str, chosen: str
) -> None:
    from scripts.hive import placement, registry

    now, names = 10_000_000, ["one", "two", "three"]
    hives = [
        {
            **registry._default(name, "no"),
            "heartbeat_at": now,
            "draining": "yes" if name == draining else "no",
            **({"memory_room": rooms[name]} if name in rooms else {}),
        }
        for name in names
    ]
    found = placement.master_hosts(hives, names, now)
    assert isinstance(found, list)
    assert [hive["id"] for hive in found] == [chosen]


def server_with_a_closed_login(setup: Any) -> None:
    from scripts.swarm.capacity import Account

    login, slot = {"claude": "shut"}, {**LOGIN_SLOT, "account": "shut"}
    write_hive(setup, id="server", ui="no", excluded=["master"], master_login=login, slots=[slot])
    setup.herdr._quota_accounts.append(Account("claude", "shut", "CLOSED", 0, 80, 1, 0))


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize("seat", ["master", "master-2"])
def test_a_listed_hive_that_excludes_masters_still_takes_one(setup: Any, seat: str) -> None:
    front_door(setup)
    root(setup)
    write_hive(setup, id="server", ui="no", excluded=["master"], master_login={"claude": "login"}, slots=[LOGIN_SLOT])
    task = {"id": seat, "seat": f"{seat}@fixture"}
    assert setup.launcher.select(listed(setup, "server", "root"), "master", task).hive == "server"


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize("seat", ["master", "master-2"])
def test_a_master_its_listed_hive_refuses_goes_on_to_the_next_one(setup: Any, seat: str) -> None:
    from scripts.hive import placement_waits

    front_door(setup)
    vm_with_master_swarms(setup)
    write_hive(setup, id="vm", draining="yes")
    server_with_a_closed_login(setup)
    root(setup)
    task = {"id": seat, "seat": f"{seat}@fixture"}
    assert setup.launcher.select(listed(setup, "vm", "server", "root"), "master", task).hive == "root"
    assert placement_waits.read(setup.store, setup.config.slug) == {}


@pytest.mark.feature("master-hive-list-selector")
def test_a_codex_master_with_a_route_goes_on_past_a_listed_hive_without_its_account(setup: Any) -> None:
    from scripts.swarm.capacity import Account

    task = {**front_door(setup), "route_kind": "subscription"}
    setup.herdr._quota_accounts.append(Account("codex", "business", "room", 0, 80, 80, 6))
    vm_with_master_swarms(setup)
    root(setup, slots=[{"harness": "codex", "account": "business", "kind": "subscription"}])
    config = replace(listed(setup, "vm", "root"), lanes={"master": {"agent": "codex"}})
    selected = setup.launcher.select(config, "master", task)
    assert (selected.hive, selected.account.name) == ("root", "business")


@pytest.mark.feature("master-hive-list-selector")
def test_a_master_whose_launch_a_listed_hive_turned_away_goes_on_to_the_next_one(setup: Any) -> None:
    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup)
    assert setup.launcher._select(listed(setup, "vm", "root"), "master", task, excluded={"vm"}).hive == "root"


@pytest.mark.feature("master-hive-list-selector")
def test_a_master_every_listed_hive_refuses_waits_once_for_the_first(setup: Any) -> None:
    from scripts.hive import placement, placement_waits

    task = front_door(setup)
    server_with_a_closed_login(setup)
    root(setup, repos=["/elsewhere"])
    config = listed(setup, "server", "root")
    first = setup.launcher.select(listed(setup, "server"), "master", task)
    assert isinstance(first, placement.Wait)
    before = placement_waits.read(setup.store, setup.config.slug)["master"]
    assert setup.launcher.select(config, "master", task) == first
    after = placement_waits.read(setup.store, setup.config.slug)["master"]
    assert (after["reason"], after["started_at"]) == (first.reason, before["started_at"])


@pytest.mark.feature("master-hive-list-selector")
def test_two_masters_of_one_pass_do_not_share_the_last_place_in_memory(setup: Any) -> None:
    front = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup)
    publish_room(setup.store, "vm", 1)
    publish_room(setup.store, "root", 5)
    config = listed(setup, "vm", "root")
    launcher = setup.launcher
    launcher.placement_cache = {}
    other = {"id": "another", "seat": "master@fixture"}
    assert [launcher.select(config, "master", task).hive for task in (front, other)] == ["vm", "root"]


@pytest.mark.feature("master-hive-list-selector")
@pytest.mark.parametrize(
    ("host", "pod", "fits"),
    [((3431, 7936), None, 2), ((1494, 7936), None, -1), ((60000, 80000), (17000, 79000), 1), (None, None, None)],
)
def test_the_memory_room_is_the_smaller_of_host_and_pod_under_the_line(
    host: tuple[int, int] | None, pod: tuple[int, int] | None, fits: int | None
) -> None:
    from scripts.hive import admission

    pairs = (("available_mb", "total_mb", host), ("pod_available_mb", "pod_total_mb", pod))
    reading = {name: size for free, total, sizes in pairs if sizes for name, size in zip((free, total), sizes)}
    assert admission.memory_room(reading, 0) == fits
    assert admission.memory_room(None, 0) is None
    assert fits is None or admission.memory_room(reading, 1) == fits - 1


@pytest.mark.feature("master-hive-list-selector")
def test_worker_lanes_ignore_the_master_hive_list(setup: Any) -> None:
    write_hive(setup, id="vm", excluded=[], slots=[LOGIN_SLOT])
    selected = setup.launcher.select(listed(setup, "root"), "eng", {"id": "task"})
    assert selected.hive in ("remote", "vm")


@pytest.mark.feature("master-hive-list-selector")
def test_an_empty_list_keeps_master_swarms_admission(setup: Any) -> None:
    task = front_door(setup)
    vm_with_master_swarms(setup)
    root(setup, heartbeat_at=1)
    assert setup.launcher.select(setup.config, "master", task).hive == "vm"


@pytest.mark.feature("master-hive-list-selector")
def test_master_hosts_returns_only_the_first_live_listed_hive_with_the_master_admitted() -> None:
    from scripts.hive import placement, registry

    now = 10_000_000
    hives = [
        {**registry._default("vm", "no"), "heartbeat_at": now},
        {**registry._default("root", "no"), "heartbeat_at": now},
        {**registry._default("stale", "no"), "heartbeat_at": 1},
    ]
    assert placement.master_hosts(hives, [], now) == hives
    found = placement.master_hosts(hives, ["stale", "root", "vm"], now)
    assert isinstance(found, list)
    [chosen] = found
    assert chosen["id"] == "root"
    assert "master" not in chosen["excluded"]
    waited = placement.master_hosts(hives, ["stale"], now)
    assert waited == placement.Wait("no listed master hive is live: stale")
    assert isinstance(waited, placement.Wait)
    assert waited.role == "master"
