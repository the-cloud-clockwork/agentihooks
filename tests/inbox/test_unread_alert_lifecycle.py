from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub.inbox_wake import InboxWake
from scripts.inbox import wake
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_alerts
from tests.inbox.test_wake import FakeHerdr, FakeLedger, W
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")


class Ledger(FakeLedger):
    def __init__(self, inbox: InboxStore) -> None:
        super().__init__()
        self.inbox = inbox
        self.doc: dict[str, Any] = {"alerts": []}
        self.rev = 0

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        super().raise_alert(slug, source, text, item)
        self.rev += 1
        ctx = SimpleNamespace(rev=self.rev, at=self.rev, dirty=False)
        ledger_alerts.raise_source(self.doc, cast(Any, ctx), source, text, item)
        ledger_alerts.deliver(self.inbox, slug, self.doc["alerts"], self.rev, "master@sw")


@pytest.fixture
def rig() -> SimpleNamespace:
    inbox = InboxStore(StoreDouble())
    store = RedisStore(inbox.redis)
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1))
    for seat, name, lane in (
        ("master@sw", "sw-master-1", "master"),
        ("slave@sw", "sw-slave-1", "slave"),
        ("eng-1@sw", "sw-eng-1", "eng"),
    ):
        store.put_agent("sw", AgentRecord(name, lane, lane, seat=seat, state="working"))
        store.seats.occupy(seat, name, at=1)
    ledger = Ledger(inbox)
    hub = InboxWake(cast(Bus, open_bus(BusConfig())), store=store, ledger=ledger, herdr=FakeHerdr({}))
    return SimpleNamespace(inbox=inbox, store=store, ledger=ledger, hub=hub)


@pytest.mark.parametrize("ending", ["closed", "gone"])
@pytest.mark.parametrize("world", ["", "remote"])
@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_hub_flush_clears_ended_alerts_without_a_wake_record_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ending: str, world: str
) -> None:
    monkeypatch.setattr("scripts.hive.scope.members", lambda redis: ["remote"])
    monkeypatch.setattr("scripts.hive.scope.member", lambda: bool(world))
    monkeypatch.setattr(InboxStore, "home", lambda self, address: world)
    inbox = InboxStore(rig.inbox.redis, world=world)
    item = inbox.send("operator", "eng-1@sw", "answer this")
    live = inbox.send("operator", "eng-1@sw", "still waiting")
    inbox.redis.sadd(inbox.key(wake.ALERTED, "sw"), item.id, live.id)
    monkeypatch.setattr("scripts.hive.scope.member", lambda: False)
    if ending == "closed":
        inbox.settle(item.id, "sw-eng-1", "done", "answered")
    else:
        inbox.redis.delete(inbox.key("item", item.id))
    rig.hub.flush()
    rig.hub.flush()
    assert [item_id for _, item_id, _ in rig.ledger.cleared] == [item.id]
    assert inbox.redis.smembers(inbox.key(wake.ALERTED, "sw")) == {live.id}


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_hub_keeps_a_legacy_alert_while_another_world_has_its_open_message(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.hive.scope.members", lambda redis: ["remote"])
    item = rig.inbox.send("operator", "eng-1@sw", "answer this")
    remote = InboxStore(rig.inbox.redis, world="remote")
    remote.redis.hset(remote.key("item", item.id), mapping=rig.inbox.redis.hgetall(rig.inbox.key("item", item.id)))
    rig.inbox.redis.sadd(rig.inbox.key(wake.ALERTED, "sw"), item.id)
    rig.inbox.settle(item.id, "sw-eng-1", "done", "moved")
    rig.hub.flush()
    assert rig.ledger.cleared == []
    remote.settle(item.id, "sw-eng-1", "done", "answered")
    rig.hub.flush()
    assert [item_id for _, item_id, _ in rig.ledger.cleared] == [item.id]


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_hub_retries_refused_alert_cleanup(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    item = rig.inbox.send("operator", "eng-1@sw", "answer this")
    rig.inbox.redis.sadd(rig.inbox.key(wake.ALERTED, "sw"), item.id)
    rig.inbox.settle(item.id, "sw-eng-1", "done", "answered")

    def refuse(*args: Any) -> None:
        raise SwarmError("ledger unavailable")

    with monkeypatch.context() as blocked:
        blocked.setattr(rig.ledger, "close_item_alerts", refuse)
        rig.hub.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key(wake.ALERTED, "sw")) == {item.id}
    rig.hub.flush()
    assert [item_id for _, item_id, _ in rig.ledger.cleared] == [item.id]


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_slave_unread_mail_has_one_renewed_alert_and_front_door_notice(rig: SimpleNamespace) -> None:
    first = rig.inbox.send("worker", "slave@sw", "first work")
    second = rig.inbox.send("worker", "slave@sw", "second work")
    for n in (1, 2, 3):
        wake.wake_pass(rig.inbox, "sw", rig.store.agents("sw"), rig.hub.herdr, rig.ledger, second.created_at + n * W, W)
    [alert] = rig.ledger.doc["alerts"]
    assert "2 messages to slave@sw" in alert["text"] and first.id in alert["text"]
    notices = [item for item in rig.inbox.inbox("master@sw") if item.sender == ledger_alerts.SENDER]
    assert len(notices) == 1
    assert not [item for item in rig.inbox.inbox("slave@sw") if item.sender == ledger_alerts.SENDER]
    alert_id = alert["id"]
    rig.inbox.settle(first.id, "sw-slave-1", "done", "answered")
    rig.hub.flush()
    [alert] = rig.ledger.doc["alerts"]
    assert alert["id"] == alert_id and second.id in alert["text"] and first.id not in alert["text"]
    assert rig.ledger.cleared == []
    rig.inbox.settle(second.id, "sw-slave-1", "done", "answered")
    rig.hub.flush()
    rig.hub.flush()
    assert [item_id for _, item_id, _ in rig.ledger.cleared] == [alert["item"]]
    assert len([item for item in rig.inbox.inbox("master@sw") if item.sender == ledger_alerts.SENDER]) == 1


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_an_unread_slave_alert_reaches_only_the_front_door_once(rig: SimpleNamespace) -> None:
    item = rig.inbox.send("worker", "slave@sw", "unread work")
    for n in (1, 2, 3):
        wake.wake_pass(rig.inbox, "sw", rig.store.agents("sw"), rig.hub.herdr, rig.ledger, item.created_at + n * W, W)
    ledger_alerts.deliver(rig.inbox, "sw", rig.ledger.doc["alerts"], rig.ledger.rev, "master@sw", since=0)
    assert len([row for row in rig.inbox.inbox("master@sw") if row.sender == ledger_alerts.SENDER]) == 1
    assert not [row for row in rig.inbox.inbox("slave@sw") if row.sender == ledger_alerts.SENDER]


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_operator_mail_keeps_its_individual_alert_and_other_alerts_keep_slave_routing(rig: SimpleNamespace) -> None:
    orders = [rig.inbox.send("operator", "slave@sw", text) for text in ("first order", "second order")]
    for n in (1, 2, 3):
        wake.wake_pass(
            rig.inbox, "sw", rig.store.agents("sw"), rig.hub.herdr, rig.ledger, orders[-1].created_at + n * W, W
        )
    assert sorted(alert["item"] for alert in rig.ledger.doc["alerts"]) == sorted(order.id for order in orders)
    rig.ledger.raise_alert("sw", ledger_alerts.SLAVE, "slave health needs repair", item="health")
    assert any("slave health needs repair" in item.text for item in rig.inbox.inbox("slave@sw"))


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_a_retired_reader_seat_does_not_raise_alerts_on_later_passes(rig: SimpleNamespace) -> None:
    rig.store.update("sw", max_eng=0)
    rig.store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "eng", seat="eng-1@sw", state="finished"))
    rig.inbox.send("worker", "eng-1@sw", "old work")
    for n in (1, 2, 3):
        wake.wake_pass(
            rig.inbox,
            "sw",
            [a for a in rig.store.agents("sw") if a.state != "finished"],
            rig.hub.herdr,
            rig.ledger,
            10**15 + n * W,
            W,
        )
        rig.hub.flush()
    assert rig.ledger.doc["alerts"] == []


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_fresh_check_keeps_engineer_case_and_detects_missing_slave_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import unread_notice_once

    assert unread_notice_once.once() is True
    monkeypatch.setattr(InboxWake, "flush", lambda self: None)
    assert unread_notice_once.once() is False


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_hub_alert_cleanup_stops_writing_when_its_guard_expires(rig: SimpleNamespace) -> None:
    items = [rig.inbox.send("operator", "eng-1@sw", "answer this") for _ in range(2)]
    for item in items:
        rig.inbox.redis.sadd(rig.inbox.key(wake.ALERTED, "sw"), item.id)
        rig.inbox.settle(item.id, "sw-eng-1", "done", "answered")
    last, cursor = max(item.id for item in items), rig.inbox.key("alert-cursor", "sw")
    rig.hub.flush(guard=lambda: rig.inbox.redis.get(cursor) != last)
    assert rig.ledger.cleared == []
    assert len(rig.inbox.redis.smembers(rig.inbox.key(wake.ALERTED, "sw"))) == 2
    rig.hub.flush()
    assert len(rig.ledger.cleared) == 2


@pytest.mark.feature("inbox-unread-alert-lifecycle-and-route")
def test_hub_alert_cleanup_is_bounded_and_moves_past_open_messages(rig: SimpleNamespace) -> None:
    items = [rig.inbox.send("operator", "eng-1@sw", "answer this") for _ in range(40)]
    for item in items:
        rig.inbox.redis.sadd(rig.inbox.key(wake.ALERTED, "sw"), item.id)
    last = max(items, key=lambda item: item.id)
    rig.inbox.settle(last.id, "sw-eng-1", "done", "answered")
    rig.hub.flush()
    assert rig.ledger.cleared == []
    rig.hub.flush()
    assert [item_id for _, item_id, _ in rig.ledger.cleared] == [last.id]
    for item in items:
        rig.inbox.settle(item.id, "sw-eng-1", "done", "answered")
    rig.hub.flush()
    assert len(rig.ledger.cleared) == 33
    rig.hub.flush()
    assert len(rig.ledger.cleared) == 40
