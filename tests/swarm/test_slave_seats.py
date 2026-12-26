from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context.quota_policy import _master as quota_master
from scripts.inbox.store import InboxStore
from scripts.routing.reservation import is_master_session
from scripts.swarm.effort_range import bounds
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger.ledger_tasks import _block_author
from scripts.swarm_v2 import masters, slave_seats
from scripts.swarm_v2.slave_seats import (
    _launch_assignment,
    _paired,
    launch_front,
    master_of_slave,
    slave_of,
    slave_seat_address,
    taken_slave_seats,
)

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"
SLAVE_SECOND = f"slave-2@{SLUG}"


def _client(server):
    from tests.store_double import StoreDouble

    return StoreDouble(server)


@pytest.fixture
def server():
    from tests.store_double import StoreServer

    return StoreServer()


@pytest.fixture
def swarm(server):
    store = RedisStore(_client(server))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    return store


@pytest.mark.feature("slave-seat-pairing")
def test_masters_held_never_counts_a_slave_record(swarm) -> None:
    from scripts.inbox.pool import live_masters

    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="working"))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    held = masters.held(swarm.redis, SLUG, swarm.agents(SLUG))
    assert held == {FRONT: "sw-master-1"}
    assert live_masters(swarm.redis, SLUG) == [FRONT]


@pytest.mark.feature("slave-seat-pairing")
def test_held_counts_any_master_lane_record_whatever_its_seat_string(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat="bogus@sw", state="working"))
    swarm.seats.occupy("bogus@sw", "sw-master-9", at=1)
    held = masters.held(swarm.redis, SLUG, swarm.agents(SLUG))
    assert held == {"bogus@sw": "sw-master-9"}


def test_slave_of_is_empty_off_a_bare_seat_that_is_not_master_shaped() -> None:
    assert slave_of("engineer") == ""


@pytest.mark.feature("slave-seat-pairing")
def test_live_masters_includes_any_master_lane_seat_string(swarm) -> None:
    from scripts.inbox.pool import live_masters

    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat="bogus@sw", state="working"))
    swarm.seats.occupy("bogus@sw", "sw-master-9", at=1)
    assert live_masters(swarm.redis, SLUG) == ["bogus@sw"]


@pytest.mark.feature("slave-lane-quota-route-parity")
def test_launch_front_follows_the_paired_masters_front_door_status() -> None:
    assert launch_front(SLUG, "slave", SLAVE_FRONT) is True
    assert launch_front(SLUG, "slave", SLAVE_SECOND) is False
    assert launch_front(SLUG, "master", FRONT) is True
    assert bounds(None, "slave", True) == bounds(None, "slave", False) == ("medium", "high")


@pytest.mark.feature("slave-lane-quota-route-parity")
def test_launch_front_matches_the_seat_before_the_first_at_sign_only() -> None:
    assert launch_front(SLUG, "slave", f"slave@second@{SLUG}") is True


@pytest.mark.feature("master-loop-deliver-accepts-slave")
def test_slave_seat_address_matches_the_bare_seat_before_the_first_at_sign_only() -> None:
    assert slave_seat_address(SLUG, f"master@second@{SLUG}") == SLAVE_FRONT


@pytest.mark.feature("master-loop-deliver-accepts-slave")
def test_slave_seat_address_is_empty_off_a_non_master_address() -> None:
    assert slave_seat_address(SLUG, f"eng@{SLUG}") == ""


@pytest.mark.feature("slave-lane-quota-route-parity")
def test_quota_open_unreserves_a_master_reserved_account_for_the_slave_lane_too(tmp_path) -> None:
    from dataclasses import replace

    from scripts.swarm.runtime import HerdrRuntime
    from tests.swarm.test_capacity import account

    runtime = HerdrRuntime(home=tmp_path)
    runtime._quota_accounts = [replace(account(), reserved="eng", cap=0, unreserved_cap=3)]
    assert [row.cap for row in runtime._quota_open("master")] == [3]
    assert [row.cap for row in runtime._quota_open("slave")] == [3]
    assert runtime._quota_open("eng") == []


@pytest.mark.feature("slave-lane-quota-route-parity")
def test_quota_account_picks_a_master_reserved_account_for_the_slave_lane_too(tmp_path) -> None:
    from dataclasses import replace

    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.tick import SpawnError
    from tests.swarm.test_capacity import account

    runtime = HerdrRuntime(home=tmp_path)
    runtime._quota_accounts = [replace(account(), reserved="eng", cap=0, unreserved_cap=3)]
    assert runtime._quota_account("claude", None, None, "master").name == "a"
    assert runtime._quota_account("claude", None, None, "slave").name == "a"
    with pytest.raises(SpawnError):
        runtime._quota_account("claude", None, None, "eng")


def test_slave_of_and_master_of_slave_round_trip() -> None:
    assert master_of_slave(slave_of("master")) == "master"
    assert master_of_slave(slave_of("master-7")) == "master-7"


@pytest.mark.feature("slave-launch-clones-master")
def test_launch_assignment_clones_the_masters_harness_model_and_account() -> None:
    from scripts.swarm.templates import DEFAULT_PROFILES

    agent = AgentRecord("sw-master-1", "master", "master", harness="claude", model="opus", account="acc-1")
    assignment = _launch_assignment(agent, SwarmConfig(SLUG, "/repo", 1, 1))
    assert assignment["harness"] == "claude"
    assert assignment["profile"] == DEFAULT_PROFILES["slave"]
    assert assignment["model"] == "opus"
    assert assignment["account"] == "acc-1"
    assert assignment["effort"] == "high"


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_run_does_nothing_once_the_swarm_is_stopping(swarm) -> None:
    config = replace(swarm.config(SLUG), state="stopping")
    assert slave_seats.run(SLUG, config, swarm, object(), {}, 0) == []


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_a_slave_spawn_that_opened_a_session_before_raising_is_kept_not_dropped(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slave whose spawn call opened a real session and then raised keeps its starting record instead of being
    dropped and relaunched into the same seat."""
    from scripts.swarm.tick import SpawnError
    from tests.swarm.test_tick import FakeRuntime

    master = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", effort="high", state="working"
    )
    swarm.put_agent(SLUG, master)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    runtime = FakeRuntime()
    spawn = runtime.spawn

    def opened(*given: Any) -> None:
        spawn(*given)
        raise SpawnError("the message store timed out")

    monkeypatch.setattr(runtime, "spawn", opened)
    config = swarm.config(SLUG)
    message, counted = slave_seats._place(SLUG, config, swarm, runtime, "slave", master, 1)

    assert "may be running" in message
    assert counted is False
    [record] = [a for a in swarm.agents(SLUG) if a.lane == "slave"]
    assert record.state == "starting"


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_a_slave_spawn_on_another_hive_with_no_report_since_is_kept_not_dropped(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slave whose spawn admitted it onto another hive, as the real path writes before it opens a session, and
    then raised is kept while that hive has published no report since: slave_seats._place reads the record the
    store holds, not a bare one, and asks may_live with the error and after_ms its SeatFailed carries."""
    from dataclasses import replace

    from scripts.storage.errors import StoreSilent
    from tests.swarm.test_tick import FakeRuntime

    master = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", effort="high", state="working"
    )
    swarm.put_agent(SLUG, master)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    runtime = FakeRuntime()

    def spawn(config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        current = next(a for a in swarm.agents(SLUG) if a.name == name)
        swarm.start_execution(SLUG, replace(current, hive="m1", runtime_target={"host_id": "m1"}, state="working"))
        raise StoreSilent("nats did not answer")

    monkeypatch.setattr(runtime, "spawn", spawn)
    config = swarm.config(SLUG)
    message, counted = slave_seats._place(SLUG, config, swarm, runtime, "slave", master, 1)

    assert "may be running" in message
    assert counted is False
    [record] = [a for a in swarm.agents(SLUG) if a.lane == "slave"]
    assert record.hive == "m1"


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_a_slave_whose_opened_session_a_later_report_leaves_out_is_dropped_and_its_transfer_waits_for_the_next(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slave that opened on another hive and whose launch then failed is dead once that hive reports after the call
    without it: the record goes and the transfer is free again, with no failed binding."""
    import json

    from scripts.handoff import transfers
    from scripts.hive import reports
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import lease, spawn_counts
    from scripts.swarm.tick import Placed
    from tests.swarm.test_tick import FakeRuntime

    master = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", effort="high", state="working"
    )
    swarm.put_agent(SLUG, master)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    predecessor = AgentRecord("sw-slave-0", "slave", "slave", state="finished", seat=SLAVE_FRONT)
    left = transfers.record(swarm, SLUG, predecessor, "recycle", "## Next\n- Read the inbox.\n", 1)
    monkeypatch.setattr(lease, "now_ms", lambda store: 2_000)
    swarm.redis.set(reports.key("m1"), json.dumps({"names": ["other-slave"], "observed_at": 2_001}))
    runtime = FakeRuntime()
    opened: list[tuple[str, str]] = []
    spawn = runtime.spawn

    def admitted(config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
        current = next(a for a in swarm.agents(SLUG) if a.name == name)
        swarm.start_execution(SLUG, replace(current, hive="m1", runtime_target={"host_id": "m1"}, state="working"))
        opened.append((name, transfers.get(swarm, SLUG, left["id"])["successor"]))
        return spawn(config, lane, name, task)

    def silent(*_given: Any) -> None:
        raise StoreSilent("nats did not answer")

    monkeypatch.setattr(runtime, "spawn", admitted)
    monkeypatch.setattr(spawn_counts, "record", silent)
    message, counted = slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master, 1)

    [(name, successor)] = opened
    assert successor == name
    assert message.startswith("slave spawn failed in seat")
    assert counted is True
    assert name not in {a.name for a in swarm.agents(SLUG)}
    [held] = transfers.list_transfers(swarm, SLUG)
    assert (held["id"], held["successor"], held["binding"]) == (left["id"], "", {"state": "pending"})


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_retire_orphans_drops_a_slave_whose_master_seat_is_gone(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-slave-1"}

        def retire(self, agent, homes) -> bool:
            return True

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, {"sw-slave-1"})
    assert any("retired orphaned slave sw-slave-1" in a for a in actions)
    assert "sw-slave-1" not in {a.name for a in swarm.agents(SLUG)}


@pytest.mark.feature("slave-survives-master-down")
def test_a_pass_retires_the_slave_of_a_removed_master_seat_at_once(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", "slave", "slave", seat=SLAVE_SECOND, state="working"))
    swarm.seats.occupy(SLAVE_SECOND, "sw-slave-2", at=1)

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-slave-2"}

        def retire(self, agent: AgentRecord, homes: Any) -> bool:
            return True

    actions = slave_seats.run(SLUG, swarm.config(SLUG), swarm, _Runtime(), {}, 1_000_000)
    assert slave_seats.RETIRED.format(name="sw-slave-2", seat=SLAVE_SECOND) in actions
    assert "sw-slave-2" not in {a.name for a in swarm.agents(SLUG)}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_paired_includes_an_occupant_with_harness_model_and_effort(swarm) -> None:
    swarm.put_agent(
        SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", effort="high")
    )
    paired = _paired(swarm, SLUG, {FRONT: "sw-master-1"})
    assert paired["master"].name == "sw-master-1"


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_paired_excludes_an_occupant_missing_harness_model_or_effort(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT))
    assert _paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_paired_excludes_a_live_master_with_no_matching_agent_record(swarm) -> None:
    assert _paired(swarm, SLUG, {FRONT: "sw-master-missing"}) == {}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_includes_a_working_slave(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    assert taken_slave_seats(swarm, SLUG, set()) == {SLAVE_FRONT}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_includes_a_finished_slave_still_in_live_names(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="finished"))
    assert taken_slave_seats(swarm, SLUG, {"sw-slave-1"}) == {SLAVE_FRONT}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_excludes_a_finished_slave_no_longer_live(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="finished"))
    assert taken_slave_seats(swarm, SLUG, set()) == set()


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_excludes_a_non_slave_lane_agent(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="working"))
    assert taken_slave_seats(swarm, SLUG, set()) == set()


@pytest.mark.feature("slave-permission-quota-parity")
def test_slave_lane_gets_master_permission_and_quota_parity() -> None:
    environ = {"AGENTIHOOKS_AGENT_NAME": "slave@abcdef-0001"}
    assert is_master_session(environ) is True
    assert quota_master(environ) is True
    assert _block_author("slave@abcdef-0001") is True
    assert _block_author("eng@abcdef-0001") is False


def test_paired_excludes_an_occupant_missing_only_harness(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, model="opus", effort="high"))
    assert _paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {}


def test_paired_excludes_an_occupant_missing_only_model(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, harness="claude", effort="high"))
    assert _paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {}


def test_paired_excludes_an_occupant_missing_only_effort(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus"))
    assert _paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {}


def test_paired_maps_a_numbered_master_address_to_its_bare_label(swarm: RedisStore) -> None:
    second = f"master-2@{SLUG}"
    swarm.put_agent(
        SLUG,
        AgentRecord("sw-master-9", "master", "master", seat=second, harness="claude", model="opus", effort="high"),
    )
    paired = _paired(swarm, SLUG, {second: "sw-master-9"})
    assert set(paired) == {"master-2"}
    assert paired["master-2"].name == "sw-master-9"


def test_retire_orphans_skips_a_non_slave_lane_agent(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return set()

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            raise AssertionError("retire must not be called for a non-slave agent")

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, set())
    assert actions == []
    assert "sw-master-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_skips_a_finished_slave(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="finished"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return set()

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            raise AssertionError("retire must not be called for a finished slave")

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, set())
    assert actions == []
    assert "sw-slave-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_skips_a_slave_whose_seat_is_not_slave_shaped(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat="", state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return set()

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            raise AssertionError("retire must not be called off a non-slave-shaped seat")

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, set())
    assert actions == []
    assert "sw-slave-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_skips_a_slave_whose_master_seat_is_still_live(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-slave-1"}

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            raise AssertionError("retire must not be called while the master seat is live")

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {FRONT: "sw-master-1"}, {"sw-slave-1"})
    assert actions == []
    assert "sw-slave-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_reports_stuck_when_a_live_slave_will_not_retire(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-slave-1"}

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            return False

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, {"sw-slave-1"})
    assert actions == [slave_seats.STUCK.format(name="sw-slave-1")]
    assert "sw-slave-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_drops_a_dead_slave_without_calling_retire(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return set()

        def retire(self, agent: AgentRecord, homes: list[Path]) -> bool:
            raise AssertionError("retire must not be called for a slave no longer live")

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, set())
    assert actions == [slave_seats.RETIRED.format(name="sw-slave-1", seat=SLAVE_FRONT)]
    assert "sw-slave-1" not in {a.name for a in swarm.agents(SLUG)}


@pytest.mark.feature("slave-seat-pairing")
def test_redirect_to_master_moves_an_open_item_and_leaves_a_closed_one_untouched(swarm: RedisStore) -> None:
    from scripts.inbox.store import InboxStore

    inbox = InboxStore(swarm.redis)
    open_item = inbox.send("operator", SLAVE_FRONT, "check this")
    closed_item = inbox.send("operator", SLAVE_FRONT, "already settled")
    inbox.close(closed_item.id, "operator", "done", "already settled")

    slave_seats._redirect_to_master(swarm, SLUG, SLAVE_FRONT, "master")

    moved = inbox.get(open_item.id)
    assert moved.address == FRONT
    assert moved.state == "pending"
    assert moved.reason == f"its slave {SLAVE_FRONT} retired"
    assert inbox.history(open_item.id)[-1]["by"] == "swarm"
    untouched = inbox.get(closed_item.id)
    assert untouched.address == SLAVE_FRONT
    assert untouched.state == "done"


@pytest.mark.feature("slave-seat-pairing")
def test_redirect_to_master_does_nothing_without_a_paired_master(swarm: RedisStore) -> None:
    from scripts.inbox.store import InboxStore

    inbox = InboxStore(swarm.redis)
    open_item = inbox.send("operator", SLAVE_FRONT, "check this")

    slave_seats._redirect_to_master(swarm, SLUG, SLAVE_FRONT, "")

    untouched = inbox.get(open_item.id)
    assert untouched.address == SLAVE_FRONT
    assert untouched.state == "pending"


@pytest.mark.feature("master-retire-moves-mail-of-every-inbox")
def test_a_retired_slave_on_a_hive_leaves_its_open_message_with_its_master_once(swarm: RedisStore) -> None:
    from scripts.hive import auth

    swarm.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    swarm.redis.sadd(auth.INDEX, "m1")
    name = swarm.names.next(SLUG, "slave")
    swarm.start_execution(
        SLUG, AgentRecord(name, "slave", "slave", seat=SLAVE_FRONT, state="working", pane_id="p1", hive="m1")
    )
    swarm.seats.occupy(SLAVE_FRONT, name, at=1)
    item = InboxStore(swarm.redis).send("operator", SLAVE_FRONT, "check this")
    assert [row.id for row in InboxStore(swarm.redis, world="m1").pending_items(SLAVE_FRONT)] == [item.id]

    slave_seats._retire_orphans(SLUG, swarm, SimpleNamespace(), {}, set())

    held = [
        (world.world, row.id, row.address, row.state)
        for world in InboxStore(swarm.redis).worlds()
        for address in (FRONT, SLAVE_FRONT)
        for row in world.inbox(address)
    ]
    assert held == [("", item.id, FRONT, "pending")]


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_place_primes_the_slave_and_clears_its_retired_report_cron(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import seat_crons
    from scripts.swarm.tick import Placed

    master_agent = AgentRecord(
        "sw-master-1",
        "master",
        "master",
        seat=FRONT,
        harness="claude",
        model="opus",
        account="acc-1",
        effort="high",
        state="working",
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    tasks: list[dict[str, Any]] = []

    def fake_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
        tasks.append(task)
        return Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    cron_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: cron_calls.append(args))
    runtime = SimpleNamespace(spawn=fake_spawn, retire=lambda agent: None)

    message, failed = slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    placed_name = next(a.name for a in swarm.agents(SLUG) if a.lane == "slave")
    assert message == f"spawned slave {placed_name} in seat {SLAVE_FRONT}"
    assert not failed
    assert tasks[0]["id"] == "slave"
    assert tasks[0]["master"] == "sw-master-1"
    assert tasks[0]["launch_assignment"]["effort"] == "high"
    assert tasks[0]["seat"] == SLAVE_FRONT
    assert cron_calls == [(SLUG, SLAVE_FRONT)]
    assert swarm.handoff(SLUG, "slave") == ""
    record = next(a for a in swarm.agents(SLUG) if a.lane == "slave")
    assert record.seat == SLAVE_FRONT
    assert record.state == "working"
    assert record.harness == "claude"


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_place_drops_the_record_and_reports_the_error_when_spawn_fails(swarm: RedisStore) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", state="working"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    from scripts.swarm.tick import SpawnError

    def failing_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise SpawnError("the host refused the launch")

    runtime = SimpleNamespace(spawn=failing_spawn, retire=lambda agent: None, live_names=lambda: set())

    message, failed = slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert "the host refused the launch" in message
    assert message.startswith("slave spawn failed in seat")
    assert failed
    assert not any(a.lane == "slave" for a in swarm.agents(SLUG))


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_place_redacts_a_token_like_launch_error_in_message_and_record(swarm: RedisStore) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", state="working"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    token = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789AB"
    from scripts.swarm.tick import SpawnError

    def failing_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise SpawnError(f"launch refused: token {token} expired")

    runtime = SimpleNamespace(spawn=failing_spawn, retire=lambda agent: None, live_names=lambda: set())

    message, failed = slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert failed
    assert token not in message
    assert "[REDACTED:github_token]" in message
    stored = slave_seats.respawn_records(swarm, SLUG)[SLAVE_FRONT]
    assert token not in stored["error"]
    assert "[REDACTED:github_token]" in stored["error"]


@pytest.mark.feature("slave-inbox-reroute")
def test_failed_slave_spawn_keeps_new_items_with_master(swarm: RedisStore) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", state="working"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, master_agent.name, at=1)
    from scripts.swarm.tick import SpawnError

    def failing_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise SpawnError("the host refused the launch")

    runtime = SimpleNamespace(spawn=failing_spawn, retire=lambda agent: None, live_names=lambda: set())
    message, failed = slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master_agent, 777)

    assert "the host refused the launch" in message
    assert failed
    assert not any(agent.lane == "slave" for agent in swarm.agents(SLUG))
    assert swarm.seats.occupant(SLAVE_FRONT).occupant
    item = InboxStore(swarm.redis, session_id="s1").send("engineer@sw", FRONT, "status check")
    assert item.address == FRONT


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize("state", ["finished", "ended"])
def test_slave_reroute_keeps_terminal_occupants_with_master(swarm: RedisStore, state: str) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state=state))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)

    item = InboxStore(swarm.redis, session_id="s1").send("engineer@sw", FRONT, "status check")

    assert item.address == FRONT


@pytest.mark.feature("slave-inbox-reroute")
def test_slave_reroute_requires_the_occupants_agent_record(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-2", "slave", "slave", seat=SLAVE_SECOND, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)

    item = InboxStore(swarm.redis, session_id="s1").send("engineer@sw", FRONT, "status check")

    assert item.address == FRONT


def test_run_skips_a_paired_master_whose_slave_seat_is_already_taken(swarm: RedisStore) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            harness="claude",
            model="opus",
            effort="high",
            state="working",
        ),
    )
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    config = swarm.config(SLUG)
    runtime = SimpleNamespace(live_names=lambda: {"sw-master-1", "sw-slave-1"})
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert actions == []


def test_run_reports_a_placed_elsewhere_refusal(swarm: RedisStore) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            harness="claude",
            model="opus",
            effort="high",
            state="working",
        ),
    )
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1"}, placement_refusal=lambda lane, task: "no room for the slave"
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert actions == ["no room for the slave"]


@pytest.mark.feature("slave-placed-first")
def test_run_never_refuses_a_slave_on_a_full_session_slot_pool(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            harness="claude",
            model="opus",
            effort="high",
            state="working",
        ),
    )
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    runtime = SimpleNamespace(live_names=lambda: {"sw-master-1"}, has_capacity=lambda config: False)
    monkeypatch.setattr(slave_seats, "_place", lambda *args: ("placed!", False))
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert actions == ["placed!"]


def test_run_places_a_paired_master_with_no_refusal(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            harness="claude",
            model="opus",
            effort="high",
            state="working",
        ),
    )
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    runtime = SimpleNamespace(live_names=lambda: {"sw-master-1"}, has_capacity=lambda config: True)
    calls: list[tuple[str, str, str, int]] = []

    def fake_place(
        slug: str,
        config: SwarmConfig,
        store: RedisStore,
        runtime: Any,
        slave_bare: str,
        master: AgentRecord,
        now_ms: int,
    ) -> tuple[str, bool]:
        calls.append((slug, slave_bare, master.name, now_ms))
        return "placed!", False

    monkeypatch.setattr(slave_seats, "_place", fake_place)
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 777)
    assert actions == ["placed!"]
    assert calls == [(SLUG, "slave", "sw-master-1", 777)]
