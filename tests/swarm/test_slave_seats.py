from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context.quota_policy import _master as quota_master
from scripts.routing.reservation import is_master_session
from scripts.swarm.effort_range import bounds, master
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_enhancement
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
    import fakeredis

    return fakeredis.FakeRedis(server=server, decode_responses=True)


@pytest.fixture
def server():
    import fakeredis

    return fakeredis.FakeServer()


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
    assert bounds(None, "slave", True) == master(True)
    assert bounds(None, "slave", False) == master(False)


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
    agent = AgentRecord("sw-master-1", "master", "master", harness="claude", model="opus", account="acc-1")
    front_assignment = _launch_assignment(agent, True)
    backend_assignment = _launch_assignment(agent, False)
    assert front_assignment["harness"] == "claude"
    assert front_assignment["model"] == "opus"
    assert front_assignment["account"] == "acc-1"
    assert front_assignment["effort"] == master(True)[0]
    assert backend_assignment["effort"] == master(False)[0]


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_run_does_nothing_once_the_swarm_is_stopping(swarm) -> None:
    config = replace(swarm.config(SLUG), state="stopping")
    assert slave_seats.run(SLUG, config, swarm, object(), {}, 0) == []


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
    doc = {"tasks": [{"id": "t1", "lane": "eng", "state": "open", "enhancement": ""}]}
    op = {"op": "task_enhancement", "id": "e1", "by": "slave@abcdef-0001", "item": "tasks/t1", "enhancement": "planned"}
    ctx: Any = SimpleNamespace(
        meta={}, refused=[], dirty=False, record=lambda *a, **k: None, stamp=lambda *a: None, slug="proof"
    )
    assert ledger_enhancement.apply(doc, op, ctx) is True
    assert doc["tasks"][0]["enhancement"] == "planned"
