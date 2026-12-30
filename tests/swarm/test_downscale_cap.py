from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from scripts import launch_admission
from scripts.hive import lanes
from scripts.swarm import seat_spawn
from scripts.swarm.store import AgentRecord, RedisStore
from tests.hub.test_admission import SLUG, ask, rig
from tests.hub.test_admission_lane_cap import offered
from tests.hub.test_admission_swarm_cap import execution
from tests.swarm.expert_fixture import mission_file, store
from tests.swarm.test_dispatch_seat import doc, priority, run, seats, swarm
from tests.swarm.test_expert_seat import experts, go, handed_off, launched, rows, started
from tests.swarm.test_tick import FakeRuntime

pytestmark = [pytest.mark.unit, pytest.mark.feature("downscale-cap-counts-everyone")]
_fixtures = rig, store, mission_file


def leave_handoff(rig: SimpleNamespace, task: str, at: int) -> None:
    rig.store.put_handoff(
        SLUG,
        task,
        "where I stopped",
        envelope={"agent": f"old-{task}", "reason": "recycle", "time": datetime.fromtimestamp(at, UTC).isoformat()},
    )


@pytest.mark.parametrize("cap", [1, 2])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_dispatcher_waits_below_live_total_without_changing_running_agents(cap: int) -> None:
    found, runtime = swarm(), FakeRuntime()
    found.update(SLUG, max_agents=cap)
    for lane in ("master", "slave"):
        found.put_agent(SLUG, AgentRecord(f"{lane}-live", lane, lane))
    before = found.agents(SLUG)
    actions = run(found, runtime, doc(priority()))
    assert len(actions) == 1 and "agents in the swarm" in actions[0] and "wait" in actions[0]
    assert seats(found) == [] and runtime.spawned == []
    assert found.agents(SLUG) == before


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_expert_successor_keeps_its_transfer_until_total_room_opens(store: RedisStore) -> None:
    started(store)
    store.update("sw", max_agents=10)
    transfer = handed_off(store, launched(store, FakeRuntime()))
    before = store.agents("sw")
    store.update("sw", max_agents=len(before))
    runtime = FakeRuntime()
    actions = go(store, runtime)
    assert len(actions) == 1 and "agents in the swarm" in actions[0]
    assert experts(store) == [] and runtime.spawned == []
    [kept] = rows(store)
    assert (kept["id"], kept["successor"], kept["binding"]) == (transfer["id"], "", {"state": "pending"})
    assert store.agents("sw") == before
    store.update("sw", max_agents=len(before) + 1)
    assert "spawned expert" in go(store, runtime)[0]


@pytest.mark.parametrize("lane", ["eng", "ci", "plan"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_successor_limits_count_masters_and_slaves_and_zero(lane: str, store: RedisStore) -> None:
    records = [("sw", row) for row in store.agents("sw")]
    store.update("sw", max_agents=2)
    scope = launch_admission.Scope("root", "sw", lane, "successor")
    limits = launch_admission._lane_limits(store, scope, records)
    total = next(limit for limit in limits if limit.name == "swarm max agents")
    assert total.used == len(records)
    budgets = launch_admission._budgets(store, scope, records)
    total_budget = next(budget for budget in budgets if budget.name == "swarm max agents")
    assert total_budget.members == frozenset(row.name for _, row in records)


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_nonterminal_agents_count_and_predecessor_is_excluded(store: RedisStore) -> None:
    store.update("sw", max_agents=3)
    found = store.agents("sw")
    assert lanes.swarm_room(store, "sw", None) == (len(found), 3)
    assert lanes.swarm_room(store, "sw", found[0].name) == (len(found) - 1, 3)


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_oldest_claimable_handoff_gets_the_first_cross_lane_place(rig: SimpleNamespace) -> None:
    from scripts import seat_priority

    request = seat_priority.Request(f"{SLUG}/t1", "eng")
    seat_priority.remember(rig.store.redis, f"swarm:{SLUG}", request, "waiting for the cap")
    rig.store.update(SLUG, max_agents=1)
    offered(rig, "younger", "plan")
    leave_handoff(rig, "t1", 1)
    leave_handoff(rig, "younger", 2)
    from tests.hub.test_handoff_ranking import ranker

    ranker(rig).poll()
    assert "waiting handoff t1" in rig.admitter.admit(SLUG, ask(task="t2", lane="ci"))["held"]
    assert "waiting handoff t1" in rig.admitter.admit(SLUG, ask(task="younger", lane="plan"))["held"]
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted["task"]["id"] == "t1"
    assert rig.store.redis.hget(seat_priority.key(f"swarm:{SLUG}"), request.identity) is None
    assert rig.store.claimant(SLUG, "t2") is None


@pytest.mark.parametrize("state", ["blocked", "done"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_unclaimable_handoffs_do_not_hold_a_place(rig: SimpleNamespace, state: str) -> None:
    rig.store.update(SLUG, max_agents=1)
    leave_handoff(rig, "t1", 1)
    rig.rows["t1"].update(state=state)
    from tests.hub.test_handoff_ranking import ranker

    ranker(rig).poll()
    assert rig.admitter.admit(SLUG, ask(task="t2", lane="ci"))["task"]["id"] == "t2"


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_hub_counts_a_pending_successor_before_claiming_the_last_place(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=1)
    rig.store.redis.hset(
        rig.store.key(SLUG, "successor-admission:total"), "successor", int(datetime.now(UTC).timestamp() * 1000)
    )
    assert rig.admitter.admit(SLUG, ask())["held"] == "1 of 1 agents in the swarm"


@pytest.mark.parametrize("lane", ["dispatch", "expert"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_final_seat_launch_rechecks_total_before_recording_or_spawning(store: RedisStore, lane: str) -> None:
    store.update("sw", max_agents=2)
    runtime = FakeRuntime()
    with pytest.raises(seat_spawn.SeatFailed) as refused:
        seat_spawn.place_seat(
            "sw", store.config("sw"), store, runtime, seat_spawn.Seat(lane, lane), 7_000, lambda _: {"id": lane}
        )
    assert "agents in the swarm" in str(refused.value.error)
    assert runtime.spawned == []


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_hub_counts_master_and_slave_against_lowered_cap(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=2)
    execution(rig, "master", "working", "hive-b")
    execution(rig, "slave", "working", "hive-c")
    assert rig.admitter.admit(SLUG, ask())["held"] == "2 of 2 agents in the swarm"


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_pending_successors_survive_later_successor_admissions(store: RedisStore) -> None:
    from scripts import seat_priority
    from scripts.swarm import local_slots

    store.update("sw", max_agents=4, max_eng=10)
    records = [("sw", row) for row in store.agents("sw")]
    for name in ("future-a", "future-b"):
        scope = launch_admission.Scope("root", "sw", "eng", name)
        request = local_slots.Successor(
            "root",
            "sw",
            name,
            10,
            budgets=launch_admission._budgets(store, scope, records),
            priority=seat_priority.Request(f"sw/{name}", "eng"),
        )
        local_slots.claim_successor(store, request)
    assert set(store.redis.hgetall(store.key("sw", "successor-admission:total"))) == {"future-a", "future-b"}
    assert lanes.swarm_room(store, "sw", None) == (4, 4)
    scope = launch_admission.Scope("root", "sw", "eng", "future-c")
    with pytest.raises(RuntimeError, match="swarm max agents"):
        local_slots.claim_successor(
            store,
            local_slots.Successor(
                "root", "sw", "future-c", 10, budgets=launch_admission._budgets(store, scope, records)
            ),
        )


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_an_expired_swarm_turn_rolls_back_the_successor_reservation(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import seat_priority
    from scripts.swarm import local_slots

    rig.store.update(SLUG, max_agents=1)
    monkeypatch.setattr(launch_admission, "sessions", lambda: [])
    monkeypatch.setattr(launch_admission.admission, "reserve_successor", lambda *args, remember_wait=True: object())
    monkeypatch.setattr(launch_admission.admission, "restore", lambda *args: None)
    original = local_slots.claim_successor

    def racing(found: RedisStore, request: local_slots.Successor, *, dry_run: bool = False) -> int:
        found.redis.delete(found.key(SLUG, "admitting"))
        assert rig.admitter.admit(SLUG, ask(task="t2", lane="ci"))["name"]
        return original(found, request, dry_run=dry_run)

    monkeypatch.setattr(local_slots, "claim_successor", racing)
    request = local_slots.Successor("root", SLUG, "future", 10, priority=seat_priority.Request("sw/future", "eng"))
    with pytest.raises(RuntimeError, match="lapsed"):
        launch_admission._claim(rig.store, request, launch_admission.Limit("hive room", 0, 10), dry_run=False)
    assert rig.store.redis.hget(rig.store.key(SLUG, "successor-admission:total"), "future") is None
    assert len(rig.store.agents(SLUG)) == 1


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_a_handoff_without_a_lane_place_does_not_hold_another_lane(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=3)
    leave_handoff(rig, "t1", 1)
    execution(rig, "eng", "working", "hive-b")
    execution(rig, "eng", "working", "hive-b")
    from tests.hub.test_handoff_ranking import ranker

    ranker(rig).poll()
    assert rig.admitter.admit(SLUG, ask(task="t2", lane="ci"))["task"]["id"] == "t2"


@pytest.mark.parametrize("waiting", ["expert", "handoff"])
@pytest.mark.feature("downscale-cap-counts-everyone")
def test_a_dispatcher_cannot_take_the_place_of_waiting_higher_priority_work(store: RedisStore, waiting: str) -> None:
    from scripts import seat_priority
    from scripts.swarm import swarm_priority

    store.update("sw", max_agents=3, max_eng=2)
    if waiting == "expert":
        seat_priority.remember(
            store.redis, "swarm:sw", seat_priority.Request("sw/expert-1", "expert"), "awaiting a place"
        )
    else:
        store.put_handoff("sw", "resume", "continuation", envelope={"reason": "quota"})
        swarm_priority.publish(store, "sw", [{"task": "resume", "lane": "eng", "at": 1}], 7_000)
    with pytest.raises(seat_spawn.SeatFailed) as refused:
        seat_spawn.place_seat(
            "sw",
            store.config("sw"),
            store,
            FakeRuntime(),
            seat_spawn.Seat("dispatch", "dispatcher"),
            7_000,
            lambda _: {"id": "dispatcher"},
        )
    assert f"waiting {waiting}" in str(refused.value.error)


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_native_admission_keys_are_granted_and_the_ready_index_is_read_only() -> None:
    from scripts.events import record_names
    from scripts.events.memory import subject_matches
    from scripts.hive import nats_grant
    from scripts.swarm.keyspace import ROOT

    allowed = nats_grant.member_claims("member", ("cycle",), member="m1")["pub"]["allow"]
    keys = [
        "swarm:cycle:admitting",
        "swarm:cycle:successor-admission:total",
        "swarm:local-slots:root",
        "swarm:seat-priority:waiting:swarm:cycle",
        "swarm:seat-priority:waiting:hive:root",
        "swarm:seat-priority:waiting:slots:root",
        "swarm:seat-priority:owner:cycle/future",
    ]
    for key in keys:
        encoded = ".".join(record_names.token(piece) for piece in f"{ROOT}:{key}".split(":"))
        subject = f"$KV.{record_names.BUCKET}.k.{encoded}"
        assert any(subject_matches(pattern, subject) for pattern in allowed), key
    encoded = ".".join(record_names.token(piece) for piece in f"{ROOT}:swarm:cycle:ready-handoffs".split(":"))
    assert not any(subject_matches(pattern, f"$KV.{record_names.BUCKET}.k.{encoded}") for pattern in allowed)


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_a_dry_successor_check_does_not_create_a_wait(store: RedisStore) -> None:
    from scripts import seat_priority
    from scripts.swarm import lease, swarm_priority

    store.update("sw", max_agents=3)
    resource = "swarm:sw"
    seat_priority.remember(store.redis, resource, seat_priority.Request("sw/expert-1", "expert"), "awaiting a place")
    before = store.redis.hgetall(seat_priority.key(resource))
    assert "waiting expert" in swarm_priority.hold(
        store, "sw", seat_priority.Request("sw/future", "eng"), lease.now_ms(store), dry_run=True
    )
    assert store.redis.hgetall(seat_priority.key(resource)) == before


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_an_ended_expert_wait_is_removed_from_global_priority(store: RedisStore) -> None:
    from scripts import seat_priority
    from scripts.swarm import expert_lineage, lease, readiness, swarm_priority
    from tests.swarm.expert_fixture import MASTER

    lineage = started(store)
    store.update("sw", max_agents=3)
    seat_priority.remember(
        store.redis, "swarm:sw", seat_priority.Request(f"sw/{lineage.id}", "expert"), "awaiting a place"
    )
    expert_lineage.stop(store, "sw", lineage.id, MASTER, "the work is complete", 7_000)
    view = readiness.view_of(store.config("sw"), {"tasks": [], "phases": [], "freezes": []}, [])
    swarm_priority.refresh(store, view, lease.now_ms(store))
    assert store.redis.hget(seat_priority.key("swarm:sw"), f"sw/{lineage.id}") is None


@pytest.mark.feature("downscale-cap-counts-everyone")
def test_a_denied_priority_change_declares_both_records(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from collections.abc import Callable, Sequence
    from typing import Any

    from scripts import seat_priority

    original = seat_priority.step

    def guarded(client: Any, body: Callable[[Any], Any], keys: Sequence[str] = ()) -> Any:
        class Declared:
            def __init__(self, commands: Any) -> None:
                self.commands = commands

            def __getattr__(self, name: str) -> Any:
                def invoke(*args: Any, **kwargs: Any) -> Any:
                    if args and isinstance(args[0], str):
                        assert args[0] in keys, f"undeclared record {args[0]}"
                    return getattr(self.commands, name)(*args, **kwargs)

                return invoke

        return original(client, lambda commands: body(Declared(commands)), keys)

    monkeypatch.setattr(seat_priority, "step", guarded)
    request = seat_priority.Request("sw/future", "eng")
    assert not seat_priority.check(store.redis, request, seat_priority.Room("swarm:sw", 0, 0)).allowed
    assert store.redis.hget(seat_priority.owner_key(request.identity), "swarm:sw") == request.member
