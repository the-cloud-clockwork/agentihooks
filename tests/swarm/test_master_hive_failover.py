"""Every master seat leaves a silent hive with its handoff, launch choice and fence, and never comes back to life."""

import json
from dataclasses import replace
from typing import Any

import pytest

from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm.tick import tick
from tests.swarm.test_master_recovery import FenceRuntime, RecoveryRuntime, _beat
from tests.swarm.test_master_recovery import patient_steps as patient_steps
from tests.swarm.test_tick import store, tasks  # noqa: F401

NOW = 10_000_000
SILENT = NOW - 300_001
LAUNCH = {"profile": "master", "harness": "claude", "model": "opus", "effort": "high", "account": "one"}


def hive(swarm: RedisStore, name: str, beat: int = NOW, login: str = "", **settings: str) -> None:
    from scripts.hive import registry

    registry.update(swarm.redis, name, ["ui=yes", *(f"{key}={value}" for key, value in settings.items())])
    fields: dict[str, Any] = {
        "heartbeat_at": beat,
        "slots": [{"harness": "claude", "account": "one", "kind": "subscription"}],
        "repos": ["/repo"],
    }
    if login:
        fields["master_logins"] = [{"harness": "claude", "account": login, "slot": 1, "week_left": 80.0}]
    registry.beat(swarm.redis, name, fields)


def seated(swarm: RedisStore, seat: str = MASTER, on: str = "lost", lane: str = MASTER, **fields: Any) -> AgentRecord:
    name = swarm.next_name("sw", lane)
    record = AgentRecord(name, lane, seat, seat=f"{seat}@sw", hive=on, runtime_target={"host_id": on})
    agent = swarm.start_execution("sw", replace(record, state="working", **{**LAUNCH, **fields}))
    swarm.seats.occupy(f"{seat}@sw", name, 1)
    return agent


def two_masters(swarm: RedisStore) -> tuple[AgentRecord, AgentRecord]:
    from scripts.swarm_v2 import masters

    masters.MasterSeats(swarm.redis).set_count("sw", 2)
    return seated(swarm), seated(swarm, "master-2")


def fail_over(swarm: RedisStore, now: int = NOW, live: set[str] | None = None) -> list[str]:
    from scripts.swarm import master_move

    runtime = RecoveryRuntime()
    runtime.live |= live or set()
    return master_move.fail_over("sw", swarm.config("sw"), swarm, runtime, now)


def states(swarm: RedisStore) -> dict[str, str]:
    return {agent.name: agent.state for agent in swarm.agents("sw")}


@pytest.mark.feature("master-hive-failover")
def test_both_masters_leave_a_silent_hive_with_their_own_handoff_and_fence(store: RedisStore) -> None:  # noqa: F811
    from scripts.handoff import transfers
    from scripts.swarm import master_move

    hive(store, "lost", SILENT)
    hive(store, "spare")
    front, second = two_masters(store)

    actions = fail_over(store)

    assert actions == [f"moved master {agent.name} off lost hive lost" for agent in (front, second)]
    assert states(store) == {front.name: "finished", second.name: "finished"}
    assert set(store.redis.hkeys(master_move.fenced("lost"))) == {front.execution_id, second.execution_id}
    moved = sorted((row["task"], row["seat"], row["predecessor"]) for row in transfers.list_transfers(store, "sw"))
    assert moved == [
        ("master", "master@sw", front.name),
        ("master-2", "master-2@sw", second.name),
    ]
    assert front.name in store.handoff("sw", "master")
    assert second.name in store.handoff("sw", "master-2")
    assert (master_move.pending(store, "sw") or {})["master"] == front.name


@pytest.mark.feature("master-hive-failover")
def test_the_recovery_handoff_carries_the_launch_choice_of_each_seat(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import profile_choice

    hive(store, "lost", SILENT)
    two_masters(store)
    fail_over(store)
    for seat in ("master", "master-2"):
        saved = profile_choice.transfer({"handoff_envelope": store.handoff_envelope("sw", seat)})
        assert {key: saved[key] for key in ("profile", "harness", "model", "account")} == {
            key: LAUNCH[key] for key in ("profile", "harness", "model", "account")
        }


@pytest.mark.feature("master-hive-failover")
def test_only_the_silent_master_of_two_moves(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move
    from scripts.swarm_v2 import masters

    hive(store, "lost", SILENT)
    hive(store, "spare")
    masters.MasterSeats(store.redis).set_count("sw", 2)
    front, second = seated(store, on="spare"), seated(store, "master-2")

    assert fail_over(store) == [f"moved master {second.name} off lost hive lost"]
    assert states(store) == {front.name: "working", second.name: "finished"}
    assert master_move.pending(store, "sw") is None
    assert store.seats.occupant("master@sw").generation == 1


@pytest.mark.feature("master-hive-failover")
def test_a_second_pass_moves_nobody_again(store: RedisStore) -> None:  # noqa: F811
    hive(store, "lost", SILENT)
    two_masters(store)
    assert len(fail_over(store)) == 2
    assert fail_over(store, NOW + 60_000) == []


@pytest.mark.feature("master-hive-failover")
def test_a_seat_a_live_master_holds_is_never_moved_for_its_stale_record(store: RedisStore) -> None:  # noqa: F811
    hive(store, "lost", SILENT)
    hive(store, "spare")
    stale = seated(store, "master-2")
    listed = store.redis.hget(store.key("sw", "agents"), stale.name)
    successor = AgentRecord(
        store.next_name("sw", MASTER), MASTER, "master-2", state="working", seat="master-2@sw", hive="spare"
    )
    live = store.start_execution("sw", successor, stale.execution_id)
    store.seats.occupy("master-2@sw", live.name, 1)
    store.redis.hset(store.key("sw", "agents"), stale.name, listed)
    assert {agent.name: agent.hive for agent in store.agents("sw")} == {stale.name: "lost", live.name: "spare"}
    assert fail_over(store, live={live.name}) == []
    assert states(store)[stale.name] == "working"
    assert store.seats.occupant("master-2@sw").occupant == live.name


@pytest.mark.feature("master-hive-failover")
def test_the_slave_beside_a_lost_master_is_fenced_too(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "lost", SILENT)
    hive(store, "spare")
    front = seated(store)
    slave = seated(store, "slave", lane=SLAVE)
    away = seated(store, "slave-2", on="spare", lane=SLAVE)
    fail_over(store)
    fences = store.redis.hkeys(master_move.fenced("lost"))
    assert set(fences) == {front.execution_id, slave.execution_id}
    assert away.execution_id not in fences


@pytest.mark.feature("master-hive-failover")
def test_a_returning_hive_ends_both_superseded_masters(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import master_move

    hive(store, "lost", SILENT)
    front, second = two_masters(store)
    fail_over(store)
    runtime = FenceRuntime()
    _beat(store, monkeypatch, runtime)
    assert {execution for execution, _ in runtime.terminated} == {front.execution_id, second.execution_id}
    assert store.redis.hlen(master_move.fenced("lost")) == 0


@pytest.mark.feature("master-hive-failover")
def test_a_superseded_master_that_comes_back_is_never_adopted(store: RedisStore) -> None:  # noqa: F811
    from scripts.tick.steps import masters as steps

    hive(store, "lost", SILENT)
    front = seated(store)
    fail_over(store)
    store.drop_agent("sw", front.name)
    runtime = RecoveryRuntime()
    runtime.live.add(front.name)
    assert steps._recover_master("sw", store.config("sw"), store, runtime, NOW + 1) == []
    assert store.agents("sw") == []


@pytest.mark.feature("master-hive-failover")
def test_the_successor_drops_a_pin_to_a_hive_that_went_silent(store: RedisStore) -> None:  # noqa: F811
    hive(store, "lost", SILENT)
    hive(store, "vm")
    seated(store)
    tick("sw", store, tasks(), RecoveryRuntime(fail=True), NOW)
    hive(store, "cluster", NOW + 400_000)
    runtime = RecoveryRuntime()
    for at in range(NOW + 400_000, NOW + 2_800_000, 400_000):
        hive(store, "cluster", at)
        tick("sw", store, tasks(), runtime, at)
        if runtime.masters:
            break
    [(_, task)] = runtime.masters
    assert "hive" not in task


@pytest.mark.feature("master-hive-failover")
@pytest.mark.parametrize(("route", "asked"), [("master-login", True), ("interactive", True), ("subscription", False)])
def test_a_moved_front_door_asks_for_a_login_only_when_it_ran_on_one(
    store: RedisStore,  # noqa: F811
    route: str,
    asked: bool,
) -> None:
    hive(store, "lost", SILENT)
    hive(store, "vm", login="one")
    seated(store, route_kind=route)
    runtime = RecoveryRuntime()
    tick("sw", store, tasks(), runtime, NOW)
    [(_, task)] = runtime.masters
    assert bool(task.get("login_only")) is asked


@pytest.mark.feature("master-hive-failover")
def test_the_fence_of_each_seat_names_its_new_generation(store: RedisStore) -> None:  # noqa: F811
    from scripts.swarm import master_move

    hive(store, "lost", SILENT)
    _, second = two_masters(store)
    before = store.seats.occupant("master-2@sw").generation
    fail_over(store)
    fence = json.loads(store.redis.hget(master_move.fenced("lost"), second.execution_id))
    assert fence == {"slug": "sw", "generation": before + 1, "at": NOW}
