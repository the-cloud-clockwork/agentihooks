import pytest

from scripts.swarm.naming import TYPES, seat_label
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters
from scripts.swarm_v2.slave_seats import master_of_slave, slave_of

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"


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
