from dataclasses import replace
from typing import Any

import pytest

from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive

FRONT = {"id": "master", "seat": "master@fixture"}
SLOT_CHOICE = ("codex", "business", "subscription")
SLOTS = [
    {"harness": "claude", "account": "account", "kind": "subscription", "cap": 6},
    {"harness": "codex", "account": "business", "kind": "subscription", "cap": 4},
]


def lane(setup: Any, agent: str, codex_seats: int = 4, **hive: Any) -> Any:
    """A swarm whose master lane is set to ``agent``, on a hive with a claude ai login, a Claude token and a Codex one."""
    from scripts.swarm.capacity import Account
    from scripts.swarm.profile_choice import ProfileDecision

    setup.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", "login", "room", 0, 80, 80, 6),
        Account("codex", "business", "room" if codex_seats else "full", 0, 80, 80, codex_seats),
    ]
    write_hive(setup, **{"excluded": [], "ui": "yes", "master_login": {"claude": "login"}, "slots": SLOTS, **hive})
    return replace(setup.config, lanes={"master": {"agent": agent}} if agent else {})


def chosen(selected: Any) -> tuple[str, str, str]:
    from scripts.hive.launch import Selection

    assert isinstance(selected, Selection), selected
    return selected.account.harness, selected.account.name, selected.route_kind


@pytest.mark.feature("hive-master-lane-harness")
@pytest.mark.parametrize(
    "task",
    [
        FRONT,
        {"id": "master-2", "seat": "master-2@fixture"},
        {**FRONT, "forced": True},
        {**FRONT, "login_only": True},
        {**FRONT, "handoff_envelope": {"launch": {"profile": "master", "harness": "claude", "account": "account"}}},
    ],
    ids=["front-door", "second-master", "forced", "moved-off-a-login", "after-a-claude-master"],
)
def test_a_master_lane_set_to_codex_takes_the_codex_account_beside_an_open_claude_login(
    setup: Any, task: dict[str, Any]
) -> None:
    config = lane(setup, "codex")
    assert chosen(setup.launcher.select(config, "master", task)) == ("codex", "business", "subscription")


@pytest.mark.feature("hive-master-lane-harness")
def test_an_explicit_route_keeps_a_codex_master_lane_off_the_claude_account_its_handoff_names(setup: Any) -> None:
    config = lane(setup, "codex")
    launch = {"profile": "master", "harness": "claude", "account": "account"}
    task = {**FRONT, "route_kind": "subscription", "handoff_envelope": {"launch": launch}}
    assert chosen(setup.launcher.select(config, "master", task)) == ("codex", "business", "subscription")


@pytest.mark.feature("hive-master-lane-harness")
@pytest.mark.parametrize(
    ("task", "expected"),
    [(FRONT, ("codex", "native", "interactive")), ({"id": "master-2", "seat": "master-2@fixture"}, SLOT_CHOICE)],
    ids=["front-door", "second-master"],
)
def test_only_the_front_door_of_a_codex_lane_takes_the_native_codex_login(
    setup: Any, task: dict[str, Any], expected: tuple[str, str, str]
) -> None:
    config = lane(setup, "codex", interactive={"claude": "", "codex": "native"})
    assert chosen(setup.launcher.select(config, "master", task)) == expected


@pytest.mark.feature("hive-master-lane-harness")
@pytest.mark.parametrize("forced", [False, True])
def test_a_master_lane_set_to_codex_waits_and_says_so_when_no_codex_account_is_open(setup: Any, forced: bool) -> None:
    from scripts.hive import placement, placement_waits

    config = lane(setup, "codex", slots=SLOTS[:1])
    expected = placement.Wait(
        "no hive for master advertises a codex slot; the master lane is set to codex and takes no other account"
    )
    assert setup.launcher.select(config, "master", {**FRONT, "forced": forced}) == expected
    assert placement_waits.read(setup.store, config.slug)["master"]["reason"] == expected.reason


@pytest.mark.feature("hive-master-lane-harness")
def test_a_full_codex_account_is_named_and_only_a_forced_master_takes_it(setup: Any) -> None:
    from scripts.hive import placement

    config = lane(setup, "codex", codex_seats=0)
    waited = setup.launcher.select(config, "master", FRONT)
    assert isinstance(waited, placement.Wait)
    assert "the master lane is set to codex" in waited.reason
    assert chosen(setup.launcher.select(config, "master", {**FRONT, "forced": True})) == (
        "codex",
        "business",
        "subscription",
    )


@pytest.mark.feature("hive-master-lane-harness")
def test_a_codex_master_is_held_to_the_cap_of_the_codex_slot_of_a_shared_account_name(setup: Any) -> None:
    from scripts.swarm.capacity import Account

    shared = [{**slot, "account": "shared"} for slot in SLOTS]
    config = lane(setup, "codex", slots=shared)
    setup.herdr._quota_accounts = [Account(harness, "shared", "room", 0, 80, 80, 6) for harness in ("claude", "codex")]
    selected = setup.launcher.select(config, "master", FRONT)
    assert chosen(selected) == ("codex", "shared", "subscription")
    assert selected.account.cap == 4


@pytest.mark.feature("hive-master-lane-harness")
def test_the_recorded_master_and_its_start_carry_the_harness_of_the_lane(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_v2.runtime.base import SpawnRequest

    config = lane(setup, "codex")
    task = {**FRONT, "controller_epoch": setup.held.epoch}
    request = SpawnRequest(config, "master", setup.store.next_name(config.slug, "master"), task)
    sent: list[Any] = []
    monkeypatch.setattr(setup.launcher, "wait", lambda order: sent.append(order))
    setup.launcher.start(request, setup.launcher.select(config, "master", task), task)
    record = setup.store.execution_occupants(config.slug)["master@fixture"]
    assert (record.harness, record.account, record.desired_route_kind) == ("codex", "business", "")
    assert [(order.harness, order.slot, order.route_kind) for order in sent] == [("codex", "business", "subscription")]


@pytest.mark.feature("hive-master-lane-harness")
@pytest.mark.parametrize("agent", ["", "auto", "claude"])
def test_a_master_lane_without_a_codex_setting_still_takes_the_claude_login(setup: Any, agent: str) -> None:
    config = lane(setup, agent)
    assert chosen(setup.launcher.select(config, "master", FRONT)) == ("claude", "login", "master-login")


@pytest.mark.feature("hive-master-lane-harness")
def test_a_codex_account_whose_reservation_is_full_is_not_tried_again_under_another_spelling(setup: Any) -> None:
    from scripts.hive import placement

    config = lane(setup, "codex", slots=[{**SLOTS[1], "account": "my-business"}])
    setup.herdr._quota_accounts = [replace(setup.herdr._quota_accounts[-1], name="my_business")]
    assert chosen(setup.launcher.select(config, "master", FRONT)) == ("codex", "my-business", "subscription")
    refused = frozenset({"codex:my-business"})
    assert isinstance(setup.launcher._select(config, "master", FRONT, accounts=refused), placement.Wait)


@pytest.mark.feature("hive-master-lane-harness")
@pytest.mark.parametrize("read", [True, False])
def test_the_registered_lane_check_passes_and_fails_once_the_lane_is_not_read(
    monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    from scripts.feature_checks import master_lane_harness
    from scripts.hive import launch
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["master-lane-harness"] is master_lane_harness.holds
    if read:
        assert master_lane_harness.holds() is True
    else:
        monkeypatch.setattr(launch, "_master_harness", lambda config: "claude")
    assert master_lane_harness.probe() is read
