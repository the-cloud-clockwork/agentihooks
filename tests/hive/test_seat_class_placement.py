"""A seat of a class tied to a hive and a login slot is ordered, started and followed there; every other order stays."""

import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import master_logins
from scripts.hive import daemon, lanes, launch, orders, placement, registry
from scripts.swarm import controller, naming, seat_classes, seat_spawn, tick
from scripts.swarm.capacity import Account
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm.tick import SpawnError
from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status
from tests.hive.test_controller_launch import begin_placed, write_hive
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_daemon import no_presence as no_presence
from tests.hive.test_daemon import redis as redis
from tests.swarm.test_runtime import _passed, _resuming
from tests.swarm.test_seat_classes import EXPERT, ON_SLOT, ROW, SEAT, TITLE, _spawn
from tests.swarm.test_seat_classes import slots as slots

pytestmark = pytest.mark.unit
RELEASE = "2.17.1700"
MARK = {"version": RELEASE, placement.CLASS_LOGINS: placement.class_login_mark(RELEASE)}
LOGINS = [
    {"harness": "claude", "account": "second", "slot": 2, "week_left": 80.0},
    {"harness": "claude", "account": "third", "slot": 3, "week_left": 80.0},
]
EXPERT_SEAT = "expert-20@fixture"


@pytest.fixture(autouse=True)
def lane_named_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        seat_classes.agent_class, "of_agent", lambda lane, profile: naming.TYPES.get(lane, "unclassified")
    )


@pytest.fixture
def expert(setup: Any) -> Any:
    """A swarm whose experts are tied to hive root and slot 3, beside a second hive with the same logins."""
    setup.herdr._profile_decision.return_value = ProfileDecision("expert", "lane", "expert")
    setup.store.update("fixture", classes={"expert": ROW})
    setup.config = setup.store.config("fixture")
    write_hive(setup, master_logins=LOGINS, **MARK)
    write_hive(setup, id="root", name="workstation", master_logins=LOGINS, **MARK)
    return setup


def _task(setup: Any) -> dict[str, Any]:
    return {
        "id": "expert-20",
        "seat": EXPERT_SEAT,
        "requires_harness": "claude",
        "controller_epoch": setup.held.epoch,
    }


def _tied(setup: Any, **row: str) -> None:
    setup.config = replace(setup.config, classes={"expert": {**ROW, **row}})


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize("named", ["root", "workstation", "gone,root"])
def test_an_expert_is_ordered_on_the_hive_and_the_login_of_its_class(expert: Any, named: str) -> None:
    _tied(expert, hives=named)
    selected = expert.launcher.select(expert.config, "expert", _task(expert))
    assert isinstance(selected, launch.Selection)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("root", "third", placement.MASTER_LOGIN)
    assert selected.master_placement is None


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize("held", ["slots", "slot:2", "slot:3"])
def test_the_login_moves_to_the_next_slot_when_the_week_of_the_first_is_used(expert: Any, held: str) -> None:
    _tied(expert, login=held)
    used = "third" if held == "slot:3" else "second"
    rows = [{**row, "week_left": 1.0} if row["account"] == used else row for row in LOGINS]
    write_hive(expert, id="root", master_logins=rows, **MARK)
    selected = expert.launcher.select(expert.config, "expert", _task(expert))
    assert isinstance(selected, launch.Selection)
    assert selected.account.name == ("second" if used == "third" else "third")


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize("held", ["slot:2", "slot:3"])
@pytest.mark.parametrize("unanswered", [False, True], ids=["live-master", "no-answer-about-masters"])
def test_the_hold_of_an_account_for_a_live_master_closes_no_login_to_an_expert(
    expert: Any, held: str, unanswered: bool
) -> None:
    _tied(expert, login=held)
    reason = "reserved master slot: workers stop at 70% of the week left"
    expert.herdr._quota_accounts = [
        Account("claude", name, "CLOSED", 1, None, 35.0, 0, reserved=reason, unreserved_cap=6, unanswered=unanswered)
        for name in ("second", "third")
    ]
    selected = expert.launcher.select(expert.config, "expert", _task(expert))
    assert isinstance(selected, launch.Selection)
    assert (selected.hive, selected.account.name) == ("root", "second" if held == "slot:2" else "third")
    pooled = expert.launcher.select(replace(expert.config, classes={}), "expert", _task(expert))
    assert isinstance(pooled, placement.Wait)


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize(
    "changes",
    [
        {"master_logins": [{**row, "week_left": 0.0} for row in LOGINS]},
        {"master_logins": []},
        {placement.CLASS_LOGINS: ""},
        {"version": "2.17.1592.dev2976"},
    ],
    ids=["every-week-used", "no-login", "older-release", "taken-back-by-an-older-release"],
)
def test_an_expert_waits_with_the_reason_and_takes_no_pool_account_and_no_other_hive(
    expert: Any, changes: dict[str, Any]
) -> None:
    write_hive(expert, id="root", **{"master_logins": LOGINS, **MARK, **changes})
    waited = expert.launcher.select(expert.config, "expert", _task(expert))
    assert waited == placement.Wait(seat_classes.NO_HIVE)
    assert seat_spawn.room_refused(SpawnError(waited.reason, "unavailable"))


@pytest.mark.feature("seat-class-hub-order")
def test_a_tied_hive_without_room_keeps_the_expert_waiting(expert: Any) -> None:
    write_hive(expert, id="root", master_logins=LOGINS, draining="yes", **MARK)
    waited = expert.launcher.select(expert.config, "expert", _task(expert))
    assert isinstance(waited, placement.Wait)
    _tied(expert, login="pool")
    pooled = expert.launcher.select(expert.config, "expert", _task(expert))
    assert isinstance(pooled, placement.Wait)
    assert pooled.reason == "no live hive takes expert"


@pytest.mark.feature("seat-class-hub-order")
def test_a_class_with_no_setting_is_ordered_on_the_pool_as_before(expert: Any) -> None:
    config = replace(expert.config, classes={})
    selected = expert.launcher.select(config, "expert", _task(expert))
    assert isinstance(selected, launch.Selection)
    assert (selected.account.name, selected.route_kind) == ("account", "subscription")
    worker = expert.launcher.select(expert.config, "eng", {"id": "t1"})
    assert isinstance(worker, launch.Selection)
    assert (worker.account.name, worker.route_kind) == ("account", "subscription")


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize("landed", ["third", "second"])
def test_the_hive_keeps_an_expert_on_the_stored_login_it_resolved(expert: Any, landed: str) -> None:
    runtime = Mock()
    decision = {"validation": {"pid": 12, "account": landed}}
    remote = {"state": "on", "detail": TITLE}
    placed = tick.Placed(
        "pane", "claude", landed, profile="expert", placement="forced", profile_decision=decision, remote_control=remote
    )
    runtime.spawn.return_value = Outcome("spawn", Status.OK, "local", placed)
    runtime.namespace.return_value = "namespace"
    runtime.table.return_value = {12: SimpleNamespace(start_time=34)}
    consumer = orders.Consumer(expert.store.redis, "root", runtime)
    expert.launcher.sleep = lambda _: begin_placed(consumer)
    name = expert.store.next_name("fixture", "expert")
    outcome = expert.launcher.spawn(SpawnRequest(expert.config, "expert", name, _task(expert)))
    assert outcome.ok, outcome.detail
    runtime.terminate.assert_not_called()
    assert (outcome.value.account, outcome.value.route_kind) == (landed, placement.MASTER_LOGIN)
    assert (outcome.value.remote_control, outcome.value.desired_route_kind) == (remote, None)
    assert expert.launcher.slots.counts() == {}
    ordered = runtime.spawn.call_args.args[0].task
    assert (ordered["route_kind"], ordered["launch_assignment"]["account"]) == (placement.MASTER_LOGIN, "third")


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize(
    ("lane", "landed", "resolved"),
    [
        ("master", "forced", True),
        ("master", "fallback", True),
        ("expert", "forced", True),
        ("expert", "fallback", False),
        ("expert", "open", False),
        ("slave", "forced", False),
    ],
)
def test_only_a_stored_login_counts_as_resolved_for_a_class_and_a_slave_stays_on_its_own(
    lane: str, landed: str, resolved: bool
) -> None:
    order = orders.Start("s", "e", 1, lane, lane, "t", "third", "claude", placement.MASTER_LOGIN, "p", 1, 2)
    decision = {"validation": {"account": "second"}}
    assert orders.resolved_master_login(order, "second", landed, decision) is resolved
    assert not orders.resolved_master_login(replace(order, route_kind="subscription"), "second", landed, decision)


@pytest.mark.feature("seat-class-hub-order")
def test_an_order_carries_no_field_an_older_hive_does_not_know(expert: Any) -> None:
    known = "slug execution_id generation profile lane task slot harness route_kind prompt_ref epoch expires_at hive"
    expert.launcher.wait = Mock(return_value="placed")
    name = expert.store.next_name("fixture", "expert")
    expert.launcher.spawn(SpawnRequest(expert.config, "expert", name, _task(expert)))
    start = expert.launcher.start_for("expert-20")
    assert start is not None and list(asdict(start)) == known.split()
    sent = json.loads(expert.store.redis.get(start.prompt_ref))
    assert "classes" not in sent and "class_logins" not in sent


@pytest.mark.feature("seat-class-hub-order")
def test_an_ordered_expert_starts_on_the_slot_of_its_class_with_remote_control(tmp_path: Path, slots: None) -> None:
    launched = {"profile": "expert", "harness": "claude", "account": "third", "model": "fable", "effort": "xhigh"}
    ordered = {"admitted_execution_id": "e1", "route_kind": placement.MASTER_LOGIN, "launch_assignment": launched}
    argv, placed = _spawn(tmp_path, ROW, **ordered)
    assert _passed(argv)[:4] == ON_SLOT
    assert (placed.route_kind, placed.remote_control) == ("interactive", {"state": "on", "detail": TITLE})
    argv, _ = _spawn(tmp_path, {}, **ordered)
    assert _passed(argv)[:4] == [*ON_SLOT[:3], "slots"]


@pytest.mark.feature("seat-class-hub-order")
@pytest.mark.parametrize(("route", "login_route"), [(placement.MASTER_LOGIN, True), ("subscription", False)])
def test_an_expert_resumes_on_the_route_the_hub_ordered(
    tmp_path: Path, slots: None, route: str, login_route: bool
) -> None:
    runner, config, agent, seen = _resuming(tmp_path, "c0ffee", "claude")
    config.slug, config.classes = "proof", {"expert": ROW}
    record = replace(
        agent, name=EXPERT, lane="expert", task="expert-20", seat=SEAT, profile="expert", hive="root", route_kind=route
    )
    placed = runner.resume(config, record, "resume")
    assert (_passed(seen["runs"][0])[:4] == ON_SLOT) is login_route
    assert placed.remote_control == (
        {"state": "on", "detail": TITLE} if login_route else {"state": "off", "detail": "flag"}
    )


@pytest.mark.feature("seat-class-hub-order")
def test_a_hive_marks_that_it_starts_classes_on_its_logins(
    redis: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, Any] = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **_: observed)
    monkeypatch.setattr(login, "logins", lambda: {3: "third"})
    monkeypatch.setattr(master_logins, "left", lambda account, now: 80.0)
    daemon.beat(redis, "machine")
    record = registry.show(redis, "machine")
    assert record is not None and placement.starts_class_logins(record)
    assert not placement.starts_class_logins({**record, "version": "2.17.1592.dev2976"})


@pytest.mark.feature("seat-class-hub-order")
def test_a_hive_outside_the_class_keeps_no_room_for_its_experts(monkeypatch: pytest.MonkeyPatch, expert: Any) -> None:
    waiting = SimpleNamespace(id="expert-20")
    monkeypatch.setattr(lanes.expert_lineage, "waiting", lambda *_: [waiting])
    monkeypatch.setattr(lanes.expert_lineage, "on_hive", lambda store, lineages, hive: lineages)
    monkeypatch.setattr(
        lanes.agent_lists, "everywhere", lambda slugs, read: SimpleNamespace(rows={s: [] for s in slugs})
    )

    def kept(hive: str) -> list[tuple[str, str]]:
        held: Any = lanes.HiveCount.__new__(lanes.HiveCount)
        held.store, held.hive, held._waiting, held._record = expert.store, hive, None, None
        held.slugs, held.agents = (lambda: ["fixture"]), None
        return held._experts()

    assert (kept("root"), kept("remote")) == ([("fixture", "expert-20")], [])


@pytest.mark.feature("seat-class-hub-order")
def test_a_tied_expert_never_overflows_to_a_machine_outside_its_class(
    expert: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: Any = controller.FencedRuntime.__new__(controller.FencedRuntime)
    held.store, held.slug, held.deployment = expert.store, "fixture", controller.HYBRID
    held._pass_memo = lambda: None
    monkeypatch.setattr(controller, "_workstation_herdr", lambda memo: True)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "remote")
    waited = placement.Wait("no hive has room", "expert")
    assert held._overflow("expert", {"id": "expert-20"}, waited, "") == "no hive has room"


@pytest.mark.feature("seat-class-hub-order")
def test_the_master_order_is_the_same_with_and_without_a_class_set(expert: Any) -> None:
    expert.herdr._profile_decision.return_value = ProfileDecision("master", "lane", "master")
    expert.herdr._quota_accounts = [Account("claude", "account", "room", 0, 80, 80, 6)]
    write_hive(expert, id="root", excluded=[], ui="yes", master_logins=LOGINS, **MARK)
    task = {"id": "master", "seat": "master@fixture"}
    asked = expert.launcher.select(expert.config, "master", task)
    assert isinstance(asked, launch.Selection) and asked.master_placement is not None
    assert asked == expert.launcher.select(replace(expert.config, classes={}), "master", task)
    assert (asked.account.name, asked.route_kind) == ("second", placement.MASTER_LOGIN)
