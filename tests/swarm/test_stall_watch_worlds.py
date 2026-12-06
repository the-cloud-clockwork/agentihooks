import json

import pytest

from scripts.hive import scope
from scripts.inbox import relay
from scripts.inbox.store import InboxStore, Item, _fields
from scripts.swarm import stall_watch
from tests.swarm.test_stall_watch import MINUTE, RUNNING, SLUG, START, Swarm, _alert_rows, _row


@pytest.fixture(autouse=True)
def controller_worlds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope, "member", lambda environ=None: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["m1", "m2"])


def _world_alert(swarm: Swarm, world: str, state: str, reason: str = "") -> Item:
    item = Item("held-alert", "swarm", "master@sw", "stall", state, START, START, reason=reason)
    inbox = InboxStore(swarm.store.redis, world=world)
    swarm.store.redis.hset(inbox.key("item", item.id), mapping=_fields(item))
    return item


@pytest.mark.feature("stall-watch-reads-every-inbox-world")
@pytest.mark.parametrize("world,relayed", [("", False), ("m2", False), ("m2", True)])
@pytest.mark.parametrize("state", ["pending", "read"])
def test_an_open_receiving_alert_stays_unanswered_and_escalates_once_until_it_closes(
    world: str, relayed: bool, state: str
) -> None:
    swarm = Swarm(RUNNING)
    item = _world_alert(swarm, world, state)
    if relayed:
        _world_alert(swarm, "", "cancelled", relay.RELAYED)
    saved = _row("t1", item.id)
    swarm.store.redis.hset(swarm.store.key(SLUG, "stall-alerts"), "t1", saved)

    assert swarm.tick(START + 10 * MINUTE) == []
    assert _alert_rows(swarm) == {"t1": saved}
    assert swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-answered")) == {}
    assert swarm.ledger.priorities == [] and swarm.posted == []
    assert stall_watch._earlier(InboxStore(swarm.store.redis), saved) == [item.id]

    assert len(swarm.tick(START + 20 * MINUTE)) == 1
    assert json.loads(_alert_rows(swarm)["t1"])["escalated"] == START + 20 * MINUTE
    assert len(swarm.ledger.priorities) == len(swarm.posted) == 1
    assert swarm.tick(START + 30 * MINUTE) == []
    assert len(swarm.ledger.priorities) == len(swarm.posted) == 1

    _world_alert(swarm, world, "done", "handled")
    assert swarm.tick(START + 31 * MINUTE) == []
    assert _alert_rows(swarm) == {}
    assert "t1" in swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-answered"))
    assert len(swarm.ledger.priorities) == len(swarm.posted) == 1
    assert stall_watch._earlier(InboxStore(swarm.store.redis), saved) == []


@pytest.mark.feature("stall-watch-reads-every-inbox-world")
@pytest.mark.parametrize("state", ["done", "cancelled", None])
def test_a_closed_or_absent_receiving_alert_still_clears_without_escalating(state: str | None) -> None:
    swarm = Swarm(RUNNING)
    if state is not None:
        _world_alert(swarm, "m2", state, "handled")
    saved = _row("t1", "held-alert")
    swarm.store.redis.hset(swarm.store.key(SLUG, "stall-alerts"), "t1", saved)

    assert swarm.tick(START + 30 * MINUTE) == []
    assert _alert_rows(swarm) == {}
    assert swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-answered")) == {"t1": saved}
    assert swarm.ledger.priorities == [] and swarm.posted == []
    assert stall_watch._earlier(InboxStore(swarm.store.redis), saved) == []
