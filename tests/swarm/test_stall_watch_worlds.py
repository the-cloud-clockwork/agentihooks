import json

import pytest

from scripts.hive import auth
from scripts.inbox.store import Gone, InboxStore, Item
from scripts.swarm.store import AgentRecord
from tests.swarm.test_stall_watch import GREEN, MINUTE, OWNER, RUNNING, SLUG, START, Swarm, _alert_rows, _full_lane

SEAT = "master@sw"


def _master_on(swarm: Swarm, hive: str) -> InboxStore:
    """Two joined hives and the master on one of them, or on the controller for ''; the inbox its mail lands in."""
    redis = swarm.store.redis
    for member in ("m1", "m2"):
        redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
        redis.sadd(auth.INDEX, member)
    master = swarm.store.next_name(SLUG, "master")
    swarm.store.start_execution(SLUG, AgentRecord(master, "master", "master", seat=SEAT, hive=hive))
    InboxStore(redis).seats.occupy(SEAT, master, 1)
    return InboxStore(redis, world=hive)


def _alert_in(inbox: InboxStore) -> Item:
    [item] = inbox.inbox(SEAT)
    return item


def _answered(swarm: Swarm) -> dict[str, str]:
    return swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-answered"))


@pytest.mark.feature("stall-watch-reads-every-inbox-world")
@pytest.mark.parametrize("read", [False, True])
@pytest.mark.parametrize("hive", ["", "m2"])
def test_an_alert_open_on_any_hive_stays_unanswered_and_escalates_once_until_it_closes(hive: str, read: bool) -> None:
    swarm = Swarm(GREEN)
    receiving = _master_on(swarm, hive)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    alert = _alert_in(receiving)
    if hive:
        with pytest.raises(Gone):
            InboxStore(swarm.store.redis).get(alert.id)
    if read:
        receiving.read(alert.id, SEAT)

    assert swarm.tick(START + 20 * MINUTE) == []
    assert _answered(swarm) == {}
    assert json.loads(_alert_rows(swarm)["t1"])["item"] == alert.id

    assert swarm.tick(START + 30 * MINUTE) == ["stall on task t1 unanswered, raised to the operator"]
    assert swarm.tick(START + 40 * MINUTE) == []
    assert len(swarm.ledger.priorities) == len(swarm.posted) == 1

    receiving.close(alert.id, SEAT, "done", "handled")
    assert swarm.tick(START + 41 * MINUTE) == []
    assert _alert_rows(swarm) == {} and list(_answered(swarm)) == ["t1"]
    assert _alert_in(receiving).id == alert.id


@pytest.mark.feature("stall-watch-reads-every-inbox-world")
@pytest.mark.parametrize("ended", ["done", "cancel", "gone"])
def test_an_alert_closed_or_gone_on_another_hive_clears_without_escalating(ended: str) -> None:
    swarm = Swarm(GREEN)
    receiving = _master_on(swarm, "m2")
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    alert = _alert_in(receiving)
    if ended == "gone":
        swarm.store.redis.delete(receiving.key("item", alert.id))
    else:
        receiving.close(alert.id, SEAT, ended, "handled")

    assert swarm.tick(START + 30 * MINUTE) == []
    assert _alert_rows(swarm) == {} and list(_answered(swarm)) == ["t1"]
    assert swarm.ledger.priorities == [] and swarm.posted == []


@pytest.mark.feature("stall-watch-reads-every-inbox-world")
@pytest.mark.parametrize("hive", ["", "m2"])
def test_a_moot_unclaimed_alert_is_settled_on_the_hive_that_holds_it(hive: str) -> None:
    swarm = Swarm(RUNNING)
    receiving = _master_on(swarm, hive)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    alert = _alert_in(receiving)
    swarm.ledger.rows["t1"].update(state="claimed", claimed_by=OWNER)
    swarm.ready["eng"] = []

    swarm.tick(START + 16 * MINUTE)
    closed = receiving.get(alert.id)
    assert (closed.state, closed.reason) == ("done", "done: task t1 was claimed")
    assert _alert_rows(swarm) == {}
