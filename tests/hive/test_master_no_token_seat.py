"""Every Claude master is placed on a hive's stored claude ai login or waits; no hive or pod gives one a token seat."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import launch, placement
from scripts.swarm import lease, seat_spawn
from scripts.swarm.capacity import Account
from scripts.swarm.tick import SpawnError
from scripts.swarm_v2.kubernetes import approved
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive
from tests.hive.test_master_fallback_launch import master
from tests.hive.test_master_placement import NOW, REPO, hive

pytestmark = pytest.mark.unit

SEATS = ["master@fixture", "master-2@fixture", "master-3@fixture"]
LOGINS = [
    {"harness": "claude", "account": "current", "slot": 2, "week_left": 20.0},
    {"harness": "claude", "account": "spare", "slot": 3, "week_left": 90.0},
]


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize("front", [True, False])
@pytest.mark.parametrize("kind", ["subscription", "api"])
def test_a_claude_master_waits_beside_an_open_token_slot(front: bool, kind: str) -> None:
    hives = [hive("tokens", slots=[{"harness": "claude", "account": "token", "kind": kind}])]
    assert placement.place_master("claude", "", REPO, hives, NOW, front) == placement.Wait(placement.NO_MASTER_LOGIN)


@pytest.mark.feature("hive-master-no-token-seat")
def test_only_the_front_door_starts_a_sign_in_on_a_hive_that_reports_no_stored_login() -> None:
    hives = [hive("bare", master_login_enabled="yes", master_login={"claude": ""}, interactive={"claude": "native"})]
    assert placement.place_master("claude", "", REPO, hives, NOW) == placement.Wait(placement.NO_MASTER_LOGIN)
    assert placement.place_master("claude", "", REPO, hives, NOW, True) == placement.MasterPlacement(
        "bare", "", placement.MASTER_LOGIN, False
    )


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize("front", [True, False])
def test_a_master_takes_the_current_login_of_a_hive_before_a_preferred_hive_of_tokens(front: bool) -> None:
    hives = [hive("tokens", prefer={"master": 0}), hive("logins", master_logins=LOGINS, prefer={"master": 5})]
    assert placement.place_master("claude", "", REPO, hives, NOW, front) == placement.MasterPlacement(
        "logins", "current", placement.MASTER_LOGIN, False
    )


@pytest.mark.feature("hive-master-no-token-seat")
def test_a_codex_master_keeps_the_slots_of_a_hive() -> None:
    slots = [{"harness": "codex", "account": "business", "kind": "subscription"}]
    assert placement.place_master("codex", "", REPO, [hive("codex", slots=slots)], NOW) == placement.MasterPlacement(
        "codex", "business", "subscription", False
    )


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("extra", [{}, {"route_kind": "subscription"}, {"route_kind": "api"}, {"forced": True}])
def test_every_master_seat_is_ordered_on_the_current_slot_login(setup: Any, seat: str, extra: dict[str, Any]) -> None:
    task = {**master(setup), "seat": seat, **extra}
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    selected = setup.launcher.select(setup.config, "master", task)
    assert isinstance(selected, launch.Selection)
    assert (selected.hive, selected.route_kind) == ("remote", placement.MASTER_LOGIN)
    assert (selected.account.name, selected.account.cap) == ("current", None)


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("extra", [{}, {"route_kind": "subscription"}, {"route_kind": "api"}, {"forced": True}])
def test_a_master_with_no_login_on_any_hive_is_held_and_not_failed(
    setup: Any, seat: str, extra: dict[str, Any]
) -> None:
    task = {**master(setup), "seat": seat, **extra}
    write_hive(setup, excluded=[], ui="yes", master_login={}, master_logins=[])
    waited = setup.launcher.select(setup.config, "master", task)
    assert waited == placement.Wait(placement.NO_MASTER_LOGIN)
    assert seat_spawn.room_refused(SpawnError(waited.reason, "unavailable"))


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize("seat", SEATS)
def test_the_hold_names_each_login_at_the_master_floor(setup: Any, seat: str) -> None:
    task = {**master(setup), "seat": seat}
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        *(Account("claude", row["account"], "CLOSED", 0, 80, 1, 0) for row in LOGINS),
    ]
    waited = setup.launcher.select(setup.config, "master", task)
    assert waited == placement.Wait(
        f"{placement.NO_MASTER_LOGIN}; current is at the master floor with 1% of its week left; "
        "spare is at the master floor with 1% of its week left"
    )
    assert seat_spawn.room_refused(SpawnError(waited.reason, "unavailable"))


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize(
    ("facts", "hosted"),
    [
        ({"master_login": {"claude": "login"}, "master_login_enabled": "yes"}, True),
        ({"master_login": {"claude": "login"}, "master_login_enabled": "yes", "draining": "yes"}, False),
        ({"interactive": {"claude": "native"}}, True),
        ({"interactive": {"claude": "native"}, "draining": "yes"}, False),
        ({"interactive": {"claude": "native"}, "master_login_enabled": "yes"}, False),
        ({"interactive": {"codex": "native"}}, False),
        ({"interactive": None}, False),
    ],
)
def test_a_hive_hosts_a_master_login_only_while_it_is_open_and_offers_one(facts: dict[str, Any], hosted: bool) -> None:
    assert placement.hosts_login({"master_login": {}, **facts}) is hosted


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize(("harness", "host"), [("claude", "vm"), ("codex", "root")])
def test_only_a_claude_master_passes_a_listed_hive_without_a_login(setup: Any, harness: str, host: str) -> None:
    task = {**master(setup), "seat": "master@fixture"}
    write_hive(setup, id="root", excluded=[], ui="yes", master_login={}, master_login_enabled="yes")
    write_hive(setup, id="vm", excluded=[], ui="yes", master_login={"claude": "login"}, master_login_enabled="yes")
    config = replace(setup.config, master_hives=["root", "vm"], lanes={"master": {"agent": harness}})
    hosts, waiting = setup.launcher._placeable(config, "master", task, lease.now_ms(setup.store))
    assert ([found["id"] for found in hosts], waiting) == ([host], None)


@pytest.mark.feature("hive-master-no-token-seat")
def test_a_worker_still_takes_the_token_slot_of_the_same_hive(setup: Any) -> None:
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    selected = setup.launcher.select(setup.config, "eng", {"id": "task"})
    assert isinstance(selected, launch.Selection)
    assert (selected.account.name, selected.route_kind) == ("account", "subscription")


@pytest.mark.feature("hive-master-no-token-seat")
@pytest.mark.parametrize(
    ("harness", "lane", "seated"),
    [("claude", "master", False), ("claude", "eng", True), ("codex", "master", True), ("codex", "eng", True)],
)
def test_approved_pod_accounts_seat_every_lane_but_a_claude_master(
    monkeypatch: pytest.MonkeyPatch, harness: str, lane: str, seated: bool
) -> None:
    quota: Any = SimpleNamespace(clock=lambda: 1000.0)
    route = approved.AccountRoute(lambda: {"key"}, quota, dict, harness)
    rows = [Account(harness, "key", approved.OPEN, 0, 80, 80, 2)]
    monkeypatch.setattr(route, "rows", lambda cap, now: rows)
    assert [seat.account for seat in route.seats(2, lane=lane)] == (["key"] if seated else [])
    assert route.choose(2, planned="key", lane=lane) == ("key" if seated else None)
