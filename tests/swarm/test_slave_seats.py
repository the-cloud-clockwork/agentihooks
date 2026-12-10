from dataclasses import replace

import pytest

from hooks.context.quota_policy import _master as quota_master
from scripts.routing.reservation import is_master_session
from scripts.swarm.effort_range import bounds, master
from scripts.swarm.naming import TYPES, seat_label
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm_ledger.ledger_tasks import _block_author
from scripts.swarm_v2 import masters, slave_seats
from scripts.swarm_v2.slave_seats import _launch_assignment, launch_front, master_of_slave, slave_of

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
def test_slave_lane_registers_and_pairs_positionally() -> None:
    assert TYPES["slave"] == "slave"
    assert seat_label("slave", 1) == "slave"
    assert seat_label("slave", 2) == "slave-2"
    assert slave_of("master") == "slave"
    assert slave_of("master-3") == "slave-3"
    assert master_of_slave("slave") == "master"
    assert master_of_slave("slave-3") == "master-3"
    assert slave_of("eng") == ""
    assert master_of_slave("eng") == ""


@pytest.mark.feature("slave-seat-pairing")
def test_masters_held_never_counts_a_slave_record(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="working"))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    held = masters.held(swarm.redis, SLUG, swarm.agents(SLUG))
    assert held == {FRONT: "sw-master-1"}


@pytest.mark.feature("slave-seat-pairing")
def test_held_counts_any_master_lane_record_whatever_its_seat_string(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat="bogus@sw", state="working"))
    swarm.seats.occupy("bogus@sw", "sw-master-9", at=1)
    held = masters.held(swarm.redis, SLUG, swarm.agents(SLUG))
    assert held == {"bogus@sw": "sw-master-9"}


@pytest.mark.feature("slave-seat-pairing")
def test_live_masters_includes_any_master_lane_seat_string(swarm) -> None:
    from scripts.inbox.pool import live_masters

    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", seat="bogus@sw", state="working"))
    swarm.seats.occupy("bogus@sw", "sw-master-9", at=1)
    assert live_masters(swarm.redis, SLUG) == ["bogus@sw"]


@pytest.mark.feature("slave-launch-clones-master")
def test_launch_assignment_clones_the_masters_harness_model_and_account() -> None:
    agent = AgentRecord("sw-master-1", "master", "master", harness="claude", model="opus", account="acc-1")
    front_assignment = _launch_assignment(agent, True)
    backend_assignment = _launch_assignment(agent, False)
    assert front_assignment == {
        "harness": "claude",
        "profile": DEFAULT_PROFILES["slave"],
        "model": "opus",
        "effort": "xhigh",
        "account": "acc-1",
    }
    assert backend_assignment["effort"] == "high"
    assert DEFAULT_PROFILES["slave"] == "master"


@pytest.mark.feature("slave-launch-clones-master")
def test_launch_front_follows_the_paired_masters_front_door_status() -> None:
    assert launch_front(SLUG, "slave", SLAVE_FRONT) is True
    assert launch_front(SLUG, "slave", SLAVE_SECOND) is False
    assert bounds(None, "slave", True) == master(True)
    assert bounds(None, "slave", False) == master(False)


@pytest.mark.feature("slave-permission-quota-parity")
def test_slave_lane_gets_master_permission_and_quota_parity() -> None:
    environ = {"AGENTIHOOKS_AGENT_NAME": "slave@abcdef-0001"}
    assert is_master_session(environ) is True
    assert quota_master(environ) is True
    assert _block_author("slave@abcdef-0001") is True
    assert _block_author("eng@abcdef-0001") is False


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_run_does_nothing_once_the_swarm_is_stopping(swarm) -> None:
    stopped = replace(swarm.config(SLUG), state="stopping")
    assert slave_seats.run(SLUG, stopped, swarm, object(), {}, 1) == []


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_retire_orphans_drops_a_slave_whose_master_seat_is_gone(swarm, monkeypatch) -> None:
    from scripts.swarm import seat_crons

    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda slug, slave: None)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)

    class _Runtime:
        def retire(self, agent, homes=()):
            return True

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, {"sw-slave-1"})
    assert actions == [slave_seats.RETIRED.format(name="sw-slave-1", seat=SLAVE_FRONT)]
    assert swarm.agents(SLUG) == []


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_paired_includes_an_occupant_with_harness_model_and_effort(swarm) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1",
            "master",
            "master",
            seat=FRONT,
            state="working",
            harness="claude",
            model="opus",
            effort="high",
        ),
    )
    agent = swarm.agents(SLUG)[0]
    assert slave_seats._paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {"master": agent}


@pytest.mark.feature("slave-seat-tick-lifecycle")
@pytest.mark.parametrize("harness,model,effort", [("", "opus", "high"), ("claude", "", "high"), ("claude", "opus", "")])
def test_paired_excludes_an_occupant_missing_harness_model_or_effort(swarm, harness, model, effort) -> None:
    swarm.put_agent(
        SLUG,
        AgentRecord(
            "sw-master-1", "master", "master", seat=FRONT, state="working", harness=harness, model=model, effort=effort
        ),
    )
    assert slave_seats._paired(swarm, SLUG, {FRONT: "sw-master-1"}) == {}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_paired_excludes_a_live_master_with_no_matching_agent_record(swarm) -> None:
    assert slave_seats._paired(swarm, SLUG, {FRONT: "missing-name"}) == {}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_includes_a_working_slave(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    assert slave_seats.taken_slave_seats(swarm, SLUG, set()) == {SLAVE_FRONT}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_includes_a_finished_slave_still_in_live_names(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="finished"))
    assert slave_seats.taken_slave_seats(swarm, SLUG, {"sw-slave-1"}) == {SLAVE_FRONT}


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_excludes_a_finished_slave_no_longer_live(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="finished"))
    assert slave_seats.taken_slave_seats(swarm, SLUG, set()) == set()


@pytest.mark.feature("slave-seat-tick-lifecycle")
def test_taken_slave_seats_excludes_a_non_slave_lane_agent(swarm) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-eng-1", "eng", "eng", seat="eng@sw", state="working"))
    assert slave_seats.taken_slave_seats(swarm, SLUG, set()) == set()
