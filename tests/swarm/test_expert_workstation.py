import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import lanes, registry
from scripts.swarm import commands, expert_lineage, expert_seat, seat_launch
from scripts.swarm.profile_choice import ProfileDecision
from scripts.swarm.store import AgentRecord, RedisStore
from tests.hive.test_controller_launch import setup, write_hive
from tests.hive.test_local_overflow import hybrid
from tests.hub.test_admission import SLUG, _lineage_running, ask, rig
from tests.hub.test_expert_room import _measured
from tests.swarm.expert_fixture import ENGINEER, MASTER, acting, mission_file, run, started, store
from tests.swarm.test_expert_mission import GOOD
from tests.swarm.test_expert_seat import NOW, Placing, experts, go, handed_off, launched

pytestmark = [pytest.mark.unit, pytest.mark.feature("expert-workstation-lineage")]
_fixtures = (store, mission_file, setup, rig)


def mark(found: RedisStore, slug: str, name: str) -> None:
    key = found.key(slug, expert_lineage.LINEAGES)
    row = json.loads(found.redis.hget(key, name) or "{}")
    row["workstation"] = True
    found.redis.hset(key, name, json.dumps(row))


@pytest.mark.feature("expert-workstation-lineage")
def test_start_keeps_the_workstation_mark_with_the_mission(
    store: RedisStore, mission_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    acting(monkeypatch, MASTER)
    assert run("sw", "expert", "start", str(mission_file), "--workstation") == 0
    row = json.loads(capsys.readouterr().out)
    assert row["workstation"] is True
    lineage = expert_lineage.get(store, "sw", row["id"])
    assert lineage.workstation is True
    assert expert_lineage.mission(store, "sw", lineage) == GOOD


@pytest.mark.feature("expert-workstation-lineage")
def test_set_marks_a_running_lineage_without_a_second_session(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    lineage, runtime = started(store), Placing()
    first = launched(store, runtime)
    acting(monkeypatch, MASTER)
    assert run("sw", "expert", "set", lineage.id, "--workstation") == 0
    assert expert_lineage.get(store, "sw", lineage.id).workstation is True
    assert expert_lineage.mission(store, "sw", lineage) == GOOD
    assert go(store, runtime) == []
    assert experts(store) == [first]
    handed_off(store, first)
    launched(store, runtime, NOW + 60_000)
    assert runtime.tasks[-1]["workstation"] is True


@pytest.mark.feature("expert-workstation-lineage")
def test_an_engineer_cannot_mark_an_expert_lineage(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    lineage = started(store)
    acting(monkeypatch, ENGINEER)
    assert run("sw", "expert", "set", lineage.id, "--workstation") == 1
    assert not expert_lineage.get(store, "sw", lineage.id).workstation


@pytest.mark.feature("expert-workstation-lineage")
def test_legacy_lineages_keep_their_unmarked_placement(store: RedisStore) -> None:
    lineage = started(store)
    key = store.key("sw", expert_lineage.LINEAGES)
    row = json.loads(store.redis.hget(key, lineage.id) or "{}")
    row.pop("workstation", None)
    store.redis.hset(key, lineage.id, json.dumps(row))
    assert not expert_lineage.get(store, "sw", lineage.id).workstation
    runtime = Placing()
    launched(store, runtime)
    assert not runtime.tasks[0].get("workstation")


@pytest.mark.feature("expert-workstation-lineage")
def test_the_first_session_and_handoff_successor_keep_the_workstation_mark(store: RedisStore) -> None:
    lineage, runtime = started(store), Placing()
    mark(store, "sw", lineage.id)
    first = launched(store, runtime)
    assert runtime.tasks[0]["workstation"] is True
    handed_off(store, first)
    second = launched(store, runtime, NOW + 60_000)
    assert second.seat == first.seat and second.name != first.name
    assert runtime.tasks[-1]["workstation"] is True
    assert runtime.tasks[-1]["generation"] == 2
    assert go(store, runtime, NOW + 120_000) == []


@pytest.mark.parametrize("live", [19, 20])
@pytest.mark.feature("expert-workstation-lineage")
def test_only_workstation_room_can_start_a_marked_expert(
    setup: Any, monkeypatch: pytest.MonkeyPatch, live: int
) -> None:
    runtime = hybrid(setup, monkeypatch, "compose")
    monkeypatch.setattr(commands, "hive_id", lambda: "anton-controller")
    setup.herdr._profile_decision.return_value = ProfileDecision("expert", "task", "expert")
    write_hive(setup, id="root", ui="yes", excluded=[], max_agents=20)
    lineage = expert_lineage.start(setup.store, "fixture", GOOD, "/missions/batch.md", "xhigh", MASTER, 1_000)
    mark(setup.store, "fixture", lineage.id)
    for index in range(live):
        name = setup.store.next_name("fixture", "eng")
        record = AgentRecord(name, "eng", name, hive="root", seat=f"eng-{index + 1}@fixture")
        admitted = setup.store.start_execution("fixture", record)
        setup.store.put_agent("fixture", admitted)
    launch = Mock(return_value=["started the expert"])
    monkeypatch.setattr(seat_launch, "start", launch)
    actions = expert_seat.run("fixture", setup.config, setup.store, runtime, NOW)
    if live == 19:
        assert actions == ["started the expert"]
    else:
        launch.assert_not_called()
        assert len(actions) == 1 and "workstation" in actions[0].lower()
        assert "workstation" in expert_lineage.launch_waits(setup.store, "fixture")[lineage.id]["reason"].lower()
    root = registry.show(setup.store.redis, "root")
    assert root is not None and root["max_agents"] == 20
    assert setup.store.seats.occupant(lineage.seat).occupant == ""


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.feature("expert-workstation-lineage")
def test_a_workstation_wait_leaves_remote_hub_workers_free(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    if marked:
        mark(rig.store, SLUG, lineage)
    _measured(rig, "48", 1)
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None
    assert ("held" not in answer) is marked
    assert expert_lineage.hold_runs(rig.store, SLUG, lineage, "hive-a", rig.admitter.clock()) is not marked
    assert rig.admitter._expert_rooms_kept().get("hive-a", 0) == int(not marked)


@pytest.mark.feature("expert-workstation-lineage")
def test_a_new_workstation_mark_releases_an_existing_remote_hive_hold(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, "2", 1)
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None and "held" in answer
    registry.beat(rig.store.redis, "hive-a", {registry.EXPERT_ROOM: {"count": 1, "at": registry.wall_ms()}})
    before = lanes.HiveCount(rig.store, "hive-a").left(None)
    assert before is not None and before.other == 0
    mark(rig.store, SLUG, lineage)
    after = lanes.HiveCount(rig.store, "hive-a").left(None)
    assert after is not None and after.other == 1


@pytest.mark.feature("expert-workstation-lineage")
def test_the_fresh_session_check_sees_a_lost_workstation_mark() -> None:
    from unittest.mock import patch

    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["expert-workstation"]()
    with patch.object(expert_lineage, "placement_task", side_effect=lambda lineage: {"id": lineage.id}):
        assert not fresh_proof.CHECKS["expert-workstation"]()


@pytest.mark.feature("expert-workstation-lineage")
def test_a_workstation_filling_during_spawn_is_named_in_the_wait(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.tick import SpawnError

    lineage = started(store)
    mark(store, "sw", lineage.id)
    runtime = Placing()

    def full(*args: Any) -> None:
        raise SpawnError("no hive for expert has room: " + "x" * 400)

    monkeypatch.setattr(runtime, "spawn", full)
    actions = go(store, runtime)
    assert len(actions) == 1 and "workstation" in actions[0].lower()
    assert "workstation" in expert_lineage.launch_waits(store, "sw")[lineage.id]["reason"].lower()
    assert experts(store) == []


def pin(found: RedisStore, slug: str, name: str, hive: str) -> expert_lineage.Lineage:
    key = found.key(slug, expert_lineage.LINEAGES)
    row = json.loads(found.redis.hget(key, name) or "{}")
    row["hive"] = hive
    found.redis.hset(key, name, json.dumps(row))
    return expert_lineage.get(found, slug, name)


@pytest.mark.feature("expert-workstation-lineage")
def test_start_keeps_the_named_hive_with_the_mission(
    store: RedisStore, mission_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    acting(monkeypatch, MASTER)
    assert run("sw", "expert", "start", str(mission_file), "--hive", "target") == 0
    row = json.loads(capsys.readouterr().out)
    assert row["hive"] == "target"
    lineage = expert_lineage.get(store, "sw", row["id"])
    assert expert_lineage.placement_task(lineage) == {"id": lineage.id, "hive": "target"}
    assert expert_lineage.mission(store, "sw", lineage) == GOOD


@pytest.mark.feature("expert-workstation-lineage")
def test_set_replaces_named_affinity_without_starting_a_second_session(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    lineage, runtime = started(store), Placing()
    first = launched(store, runtime)
    acting(monkeypatch, MASTER)
    assert run("sw", "expert", "set", lineage.id, "--hive", "target") == 0
    named = expert_lineage.get(store, "sw", lineage.id)
    assert expert_lineage.placement_task(named) == {"id": lineage.id, "hive": "target"}
    assert go(store, runtime) == []
    assert experts(store) == [first]
    assert run("sw", "expert", "set", lineage.id, "--workstation") == 0
    local = expert_lineage.get(store, "sw", lineage.id)
    assert expert_lineage.placement_task(local) == {"id": lineage.id, "workstation": True}
    assert getattr(local, "hive", None) == ""


@pytest.mark.feature("expert-workstation-lineage")
def test_the_first_session_and_handoff_successor_keep_the_named_hive(store: RedisStore) -> None:
    lineage, runtime = started(store), Placing()
    pin(store, "sw", lineage.id, "target")
    first = launched(store, runtime)
    assert runtime.tasks[0]["hive"] == "target"
    handed_off(store, first)
    second = launched(store, runtime, NOW + 60_000)
    assert second.seat == first.seat and second.name != first.name
    assert runtime.tasks[-1]["hive"] == "target"
    assert runtime.tasks[-1]["generation"] == 2


@pytest.mark.parametrize("hive", ["target", "other"])
@pytest.mark.feature("expert-workstation-lineage")
def test_a_named_lineage_is_counted_only_on_its_hive(store: RedisStore, hive: str) -> None:
    lineage = started(store)
    named = pin(store, "sw", lineage.id, "target")
    assert expert_lineage.on_hive(store, [named], hive) == ([named] if hive == "target" else [])


@pytest.mark.parametrize("target", ["hive-a", "other"])
@pytest.mark.feature("expert-workstation-lineage")
def test_a_named_wait_holds_no_other_hives_worker_room(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    lineage = _lineage_running(rig, monkeypatch, SLUG, "")
    pin(rig.store, SLUG, lineage, target)
    _measured(rig, "48", 1)
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None
    assert ("held" in answer) is (target == "hive-a")
    assert expert_lineage.hold_runs(rig.store, SLUG, lineage, "hive-a", rig.admitter.clock()) is (target == "hive-a")


@pytest.mark.parametrize("target", ["remote", "other"])
@pytest.mark.feature("expert-workstation-lineage")
def test_named_affinity_controls_actual_hive_selection(setup: Any, target: str) -> None:
    from scripts.hive import placement

    setup.herdr._profile_decision.return_value = ProfileDecision("expert", "task", "expert")
    lineage = expert_lineage.start(setup.store, "fixture", GOOD, "mission", "xhigh", MASTER, 1_000)
    named = pin(setup.store, "fixture", lineage.id, target)
    selected = setup.launcher.select(setup.config, "expert", expert_lineage.placement_task(named))
    if target == "remote":
        assert not isinstance(selected, placement.Wait)
        assert selected.hive == target
    else:
        assert isinstance(selected, placement.Wait)
        assert "belongs to hive other" in selected.reason


@pytest.mark.parametrize("old_wait", ["none", "same", "other"])
@pytest.mark.feature("expert-workstation-lineage")
def test_a_named_selection_wait_leaves_an_unrelated_hive_free(setup: Any, old_wait: str) -> None:
    from scripts import seat_priority
    from scripts.hive import placement

    setup.herdr._profile_decision.return_value = ProfileDecision("expert", "task", "expert")
    lineage = expert_lineage.start(setup.store, "fixture", GOOD, "mission", "xhigh", MASTER, 1_000)
    named = pin(setup.store, "fixture", lineage.id, "other")
    if old_wait != "none":
        member = f"fixture/{lineage.id}" if old_wait == "same" else "fixture/old-expert"
        target = "remote" if old_wait == "same" else "other"
        seat_priority.remember(
            setup.store.redis, "hive:remote", seat_priority.Request(member, "expert", hive=target), "full"
        )
    waiting = setup.launcher.select(setup.config, "expert", expert_lineage.placement_task(named))
    assert isinstance(waiting, placement.Wait)
    setup.herdr._profile_decision.return_value = ProfileDecision("engineer", "task", "engineer")
    worker = setup.launcher.select(setup.config, "eng", {"id": "worker"})
    assert not isinstance(worker, placement.Wait)
    assert worker.hive == "remote"


@pytest.mark.feature("expert-workstation-lineage")
def test_a_late_old_affinity_check_keeps_a_newer_members_wait(store: RedisStore) -> None:
    from scripts import seat_priority

    newer = seat_priority.Request("new-expert", "expert", hive="remote", owner="lineage")
    seat_priority.remember(store.redis, "hive:remote", newer, "full")
    old = seat_priority.Request("old-expert", "expert", hive="other", owner="lineage")
    room = seat_priority.Room("hive:remote", 1, 0)
    assert not seat_priority.check(store.redis, old, room).allowed
    assert not seat_priority.check(store.redis, seat_priority.Request("worker", "eng"), room).allowed


@pytest.mark.feature("expert-workstation-lineage")
def test_named_affinity_is_rechecked_before_the_final_reservation(setup: Any) -> None:
    from scripts.hive import admission

    lineage = expert_lineage.start(setup.store, "fixture", GOOD, "mission", "xhigh", MASTER, 1_000)
    named = pin(setup.store, "fixture", lineage.id, "other")
    selected = SimpleNamespace(
        hive="remote", master_placement=None, first=False, profile=ProfileDecision("expert", "task", "expert")
    )
    request = SimpleNamespace(name="next-expert", lane="expert", task=expert_lineage.placement_task(named))
    assert "belongs to hive other" in setup.launcher.reserve_room(request, selected)
    assert admission.pending(setup.store.redis, "remote") == 0


@pytest.mark.feature("expert-workstation-lineage")
def test_legacy_lineages_have_no_named_hive_affinity(store: RedisStore) -> None:
    lineage = started(store)
    assert getattr(expert_lineage.get(store, "sw", lineage.id), "hive", None) == ""
    assert "hive" not in json.loads(store.redis.hget(store.key("sw", expert_lineage.LINEAGES), lineage.id))
    assert expert_lineage.placement_task(lineage) == {"id": lineage.id}
