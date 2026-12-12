import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
SECOND = f"master-2@{SLUG}"
SLAVE_SECOND = f"slave-2@{SLUG}"


@pytest.fixture
def swarm() -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    store.put_agent(SLUG, AgentRecord("sw-slave-2", "slave", "slave", seat=SLAVE_SECOND, state="working"))
    store.seats.occupy(SECOND, "sw-master-2", at=1)
    store.seats.occupy(SLAVE_SECOND, "sw-slave-2", at=1)
    return store


@pytest.mark.feature("masters-channel-notice-skips-slave")
def test_keep_seat_send_stays_on_the_master_seat_while_its_slave_is_live(swarm: RedisStore) -> None:
    item = InboxStore(swarm.redis, keep_seat=True).send("sw-master-1", SECOND, "channel notice", fyi=True)

    assert item.address == SECOND
    assert InboxStore(swarm.redis).inbox(SLAVE_SECOND) == []


@pytest.mark.feature("masters-channel-notice-skips-slave")
def test_default_send_still_reroutes_to_the_live_slave(swarm: RedisStore) -> None:
    item = InboxStore(swarm.redis).send("sw-master-1", SECOND, "status check")

    assert item.address == SLAVE_SECOND


@pytest.mark.feature("masters-channel-notice-skips-slave")
def test_keep_seat_send_carries_the_seat_through_a_cross_world_forward(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "m1")

    item = InboxStore(swarm.redis, world="", keep_seat=True).send("sw-master-1", SECOND, "channel notice", fyi=True)

    assert item.address == SECOND
    assert [kept.id for kept in InboxStore(swarm.redis, world="m1").inbox(SECOND)] == [item.id]
    assert InboxStore(swarm.redis, world="m1").inbox(SLAVE_SECOND) == []
