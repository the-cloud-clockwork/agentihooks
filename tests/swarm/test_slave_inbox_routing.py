import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2.slave_seats import reroute_item

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SECOND = f"master-2@{SLUG}"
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


@pytest.mark.feature("slave-inbox-reroute")
def test_inbox_reroute_sends_non_operator_items_to_the_live_slave(swarm) -> None:
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    assert reroute_item(swarm.redis, "eng@abcdef-0001", FRONT) == SLAVE_FRONT
    assert reroute_item(swarm.redis, "operator", FRONT) == FRONT
    assert reroute_item(swarm.redis, SECOND, FRONT) == FRONT
    assert reroute_item(swarm.redis, SLAVE_FRONT, FRONT) == FRONT


@pytest.mark.feature("slave-inbox-reroute")
def test_inbox_reroute_keeps_items_with_the_master_when_no_slave_is_live(swarm) -> None:
    assert reroute_item(swarm.redis, "eng@abcdef-0001", FRONT) == FRONT


@pytest.mark.feature("slave-inbox-reroute")
def test_send_reroutes_a_masters_item_to_its_live_slave(swarm) -> None:
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    inbox = InboxStore(swarm.redis, session_id="s1")
    item = inbox.send("eng@abcdef-0001", FRONT, "status check")
    assert item.address == SLAVE_FRONT
