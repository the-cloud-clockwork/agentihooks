import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.inbox import wake
from scripts.inbox.bus import Message, SeatInbox
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = pytest.mark.unit
W = 300_000


@pytest.fixture
def rig(monkeypatch):
    from scripts.hub.inbox_wake import InboxWake
    from scripts.hub.timers import Timers
    from scripts.inbox.store import InboxStore
    from scripts.swarm.store import AgentRecord, RedisStore
    from tests.store_double import StoreDouble

    clock = SimpleNamespace(now=1000)
    monkeypatch.setattr("scripts.inbox.store.now_ms", lambda: clock.now)
    monkeypatch.setattr("scripts.inbox.bus.time.time_ns", lambda: clock.now * 1_000_000)
    inbox = InboxStore(StoreDouble())
    worker = AgentRecord("worker", "eng", "task", pane_id="p1", harness="codex")
    master = AgentRecord("boss", "master", "master", seat="master@sw")
    store = SimpleNamespace(redis=inbox.redis, agents=lambda slug: [worker, master], key=RedisStore(inbox.redis).key)
    bus, herdr, ledger = open_bus(BusConfig()), FakeHerdr({"p1": "idle"}), FakeLedger()
    reactor = InboxWake(bus, store=store, herdr=herdr, ledger=ledger, clock=lambda: clock.now)
    return SimpleNamespace(
        bus=bus,
        inbox=inbox,
        clock=clock,
        herdr=herdr,
        ledger=ledger,
        reactor=reactor,
        store=store,
        timers=Timers(bus, lambda: clock.now),
        reader=bus.events.consumer("proof", "swarm.*.>"),
    )


def pump(rig):
    for _ in range(50):
        deliveries = rig.reader.fetch(100, 0)
        if not deliveries:
            return
        for delivery in deliveries:
            event = delivery.event
            rig.reactor.handle(event)
            if event.type in {"deadline.scheduled", "deadline.cancelled"}:
                rig.timers.handle(event)
            delivery.ack()
    pytest.fail("inbox timer events did not settle")


def send(rig, address="worker"):
    item = rig.inbox.send("sender", address, "read this request")
    event = SeatInbox(rig.bus, "sw").send(address, Message(item.id, item.sender, item.text))
    pump(rig)
    return item, event


def advance(rig, at):
    rig.clock.now = at
    rig.timers.fire()
    pump(rig)


def steps(rig, item):
    return [row["event"] for row in rig.inbox.history(item.id) if "event" in row]


@pytest.mark.feature("inbox-wake-timer-ladder")
def test_timer_retries_three_wakes_then_escalates_to_master_and_operator_without_tick(rig: SimpleNamespace) -> None:
    item, _ = send(rig)
    advance(rig, 1000)
    assert steps(rig, item) == ["woken"]
    advance(rig, 1000 + W - 1)
    assert len(rig.herdr.prompts) == 1
    advance(rig, 1000 + W)
    advance(rig, 1000 + 2 * W)
    assert len(rig.herdr.prompts) == 3
    advance(rig, 1000 + 3 * W)
    assert steps(rig, item) == ["woken", "woken", "woken", "escalated_master"]
    assert len(rig.inbox.inbox("master@sw")) == 1
    assert rig.ledger.alerts == [] and rig.ledger.followups == []
    advance(rig, 1000 + 4 * W)
    assert steps(rig, item)[-1] == "escalated_operator"
    assert rig.ledger.alert_keys[0][0] == "inbox"


@pytest.mark.feature("inbox-wake-timer-ladder")
def test_busy_pane_escalates_on_timer_and_never_receives_typed_input(rig):
    rig.herdr.status["p1"] = "working"
    item, _ = send(rig)
    advance(rig, 1000)
    advance(rig, 1000 + W)
    assert rig.herdr.prompts == []
    assert steps(rig, item) == ["escalated_master"]


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_failed_hub_wake_is_logged_with_its_reason(rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
    def broken(agent: object, text: str) -> None:
        raise TimeoutError("herdr hung")

    rig.herdr.prompt = broken
    item, _ = send(rig)
    advance(rig, 1000)
    assert "woken" not in steps(rig, item)
    assert (
        f"hub: inbox wake swarm=sw: wake of worker for message {item.id} failed: "
        "herdr could not prompt worker: herdr hung"
    ) in capsys.readouterr().err


@pytest.mark.feature("inbox-wake-timer-ladder")
def test_master_mail_uses_timer_to_escalate_straight_to_operator(rig):
    item, _ = send(rig, "boss")
    advance(rig, 1000 + W)
    assert rig.herdr.prompts == []
    assert steps(rig, item) == ["escalated_operator"]
    assert rig.ledger.alert_keys[0][0] == "inbox"


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_timer_restart_and_duplicate_arrival_do_not_repeat_wakes(rig):
    from scripts.hub.inbox_wake import InboxWake
    from scripts.hub.timers import Timers

    item, event = send(rig)
    advance(rig, 1000)
    rig.reactor = InboxWake(
        rig.bus, store=rig.reactor.store, herdr=rig.herdr, ledger=rig.ledger, clock=lambda: rig.clock.now
    )
    rig.timers = Timers(rig.bus, lambda: rig.clock.now)
    rig.reactor.handle(event)
    advance(rig, 1000)
    assert steps(rig, item) == ["woken"]
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_closed_item_and_unrelated_deadline_never_advance_ladder(rig):
    item, event = send(rig)
    rig.inbox.close(item.id, "worker", "done", "handled")
    advance(rig, 1000 + W)
    rig.reactor.handle(replace(event, type="execution.changed"))
    assert rig.herdr.prompts == []
    assert rig.ledger.alerts == [] and rig.ledger.followups == []
    assert steps(rig, item) == []


@pytest.mark.parametrize(("source_world", "target_world"), [("", "hive"), ("hive", "")])
@pytest.mark.parametrize("flushed", [False, True])
def test_world_move_transfers_the_wake_to_its_destination(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, source_world: str, target_world: str, flushed: bool
) -> None:
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore

    monkeypatch.setattr(scope, "member", lambda: True)
    source = InboxStore(rig.inbox.redis, world=source_world)
    target = InboxStore(rig.inbox.redis, world=target_world)
    monkeypatch.setattr(type(source.names), "slug_of", lambda self, name: "sw")
    monkeypatch.setattr(InboxStore, "home", lambda self, address: source_world)
    item = source.send("sender", "worker", "moved request")
    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    if flushed:
        rig.reactor.flush()
        pump(rig)
    monkeypatch.setattr(InboxStore, "home", lambda self, address: target_world)
    source.move_world(item.id, target, "swarm", "worker moved")
    assert source.redis.smembers(source.key("wake-outbox")) == set()
    assert target.redis.smembers(target.key("wake-outbox")) == {item.id}
    assert not source.redis.exists(source.key("item", item.id))
    rig.reactor.flush()
    rig.reactor.flush()
    pump(rig)
    advance(rig, 1000)
    assert rig.herdr.prompts == [("p1", wake.WAKE_TEXT)]
    assert [row["event"] for row in target.history(item.id) if "event" in row] == ["woken"]
    assert source.redis.smembers(source.key("wake-outbox")) == set()
    assert target.redis.smembers(target.key("wake-outbox")) == set()


@pytest.mark.feature("inbox-redirect-carries-unsent-wake")
@pytest.mark.parametrize(("source_world", "target_world"), [("", "hive"), ("hive", "")])
@pytest.mark.parametrize("flushed", [False, True])
def test_a_redirect_into_another_world_wakes_its_new_receiver_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, source_world: str, target_world: str, flushed: bool
) -> None:
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore

    source = InboxStore(rig.inbox.redis, world=source_world)
    monkeypatch.setattr(scope, "member", lambda: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    monkeypatch.setattr(InboxStore, "home", lambda self, name: target_world if name == "worker" else source_world)
    monkeypatch.setattr(type(source.names), "slug_of", lambda self, name: "sw")
    item = source.send("sender", "gone", "moved request")
    if flushed:
        rig.reactor.flush()
        pump(rig)

    source.redirect(item.id, "swarm", "worker", "gone left")

    rig.reactor.flush()
    rig.reactor.flush()
    pump(rig)
    advance(rig, 1000)
    assert rig.herdr.prompts == [("p1", wake.WAKE_TEXT)]
    assert [world.redis.scard(world.key("wake-outbox")) for world in rig.inbox.worlds()] == [0, 0]


def test_hive_mail_is_resolved_from_its_own_world(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore

    monkeypatch.setattr(scope, "member", lambda: True)
    member = InboxStore(rig.inbox.redis, world="hive")
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "hive")
    item = member.send("sender", "worker", "hive request")
    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    SeatInbox(rig.bus, "sw").send(item.address, Message(item.id, item.sender, item.text))
    pump(rig)
    advance(rig, 1000)
    assert [row.get("event") for row in member.history(item.id) if "event" in row] == ["woken"]
    assert rig.herdr.prompts == [
        (
            "p1",
            wake.WAKE_TEXT,
        )
    ]


@pytest.mark.feature("inbox-wake-unconfirmed-redelivery")
def test_unconfirmed_delivery_requeues_and_keeps_timer_retries_without_tick(rig):
    item, _ = send(rig)
    rig.inbox.deliver(item.id, "worker")
    advance(rig, 1000)
    assert rig.herdr.prompts == []
    advance(rig, 1000 + W)
    assert rig.inbox.get(item.id).state == "pending"
    assert steps(rig, item) == ["woken"]


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_persisted_next_deadline_is_republished_after_publish_failure(rig, monkeypatch):
    from scripts.events import deadlines
    from scripts.events.envelope import Envelope

    item, _ = send(rig)
    requests = rig.bus.events.consumer("requests-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    expired = deadlines.expired(requests[0].event)
    publish = rig.bus.events.publish

    def fail(subject, event):
        raise ConnectionError("bus disconnected")

    monkeypatch.setattr(rig.bus.events, "publish", fail)
    with pytest.raises(ConnectionError, match="bus disconnected"):
        rig.reactor.handle(expired)
    monkeypatch.setattr(rig.bus.events, "publish", publish)
    rig.reactor.handle(expired)
    saved = Envelope.decode(rig.reactor.state.get(rig.reactor._key("sw", item.id)).value)
    assert saved.version == 2
    assert saved.data["deadline_ms"] == 1000 + W
    pump(rig)
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("inbox-wake-arrival-outbox")
def test_failed_arrival_publication_stays_in_the_durable_outbox(rig, monkeypatch):
    from scripts.swarm.naming import NameRegistry

    monkeypatch.setattr(NameRegistry, "slug_of", lambda self, name: "sw")
    item = rig.inbox.send("sender", "worker", "request during bus outage")
    publish = rig.bus.events.publish
    monkeypatch.setattr(rig.bus.events, "publish", lambda *args: (_ for _ in ()).throw(ConnectionError("disconnected")))
    rig.reactor.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key("wake-outbox")) == {item.id}
    monkeypatch.setattr(rig.bus.events, "publish", publish)
    rig.reactor.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key("wake-outbox")) == set()
    pump(rig)
    advance(rig, 1000)
    assert steps(rig, item) == ["woken"]


def test_suppressed_escalation_reference_has_no_millisecond_timer_loop(rig):
    rig.herdr.status["p1"] = "working"
    item = rig.inbox.send("sender", "worker", "request", ref="inbox-escalation:original")
    SeatInbox(rig.bus, "sw").send(item.address, Message(item.id, item.sender, item.text, item.ref))
    pump(rig)
    advance(rig, 1000 + W)
    advance(rig, 1000 + W + 1)
    assert steps(rig, item) == []
    requests = rig.bus.events.consumer("bounded-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    assert [row.event.data["deadline_ms"] for row in requests] == [1000, 1000 + 2 * W]


@pytest.mark.feature("inbox-wake-hub-wiring")
def test_production_reactors_drive_wakes_through_hub_delivery(rig):
    from scripts.hub.registry import Registry
    from scripts.hub.runner import HubRunner

    item, _ = send(rig)
    hub = HubRunner(
        rig.bus,
        Registry([rig.reactor.reactor(), rig.reactor.expiry_reactor(), rig.timers.reactor()]),
        "hub-proof",
        clock=lambda: rig.clock.now,
    )
    for _ in range(6):
        hub.run_once(timeout_ms=0)
    assert steps(rig, item) == ["woken"]
    rig.clock.now += W
    for _ in range(6):
        hub.run_once(timeout_ms=0)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("events-outage-hold-hub-agents")
def test_outage_time_is_excluded_before_timer_retry(rig: SimpleNamespace) -> None:
    from scripts.swarm import outage

    item, _ = send(rig)
    advance(rig, 1000)
    outage.observe("sw", "provider", ["worker (codex): stream disconnected before completion"], 1100)
    outage.share(rig.store, "sw", rig.clock.now)
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken"]
    outage.observe("sw", "provider", [], 1100 + W)
    outage.share(rig.store, "sw", rig.clock.now)
    advance(rig, 1000 + 2 * W - 1)
    assert steps(rig, item) == ["woken"]
    advance(rig, 1000 + 2 * W)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("events-outage-hold-hub-agents")
def test_the_hub_wake_reads_the_outage_the_tick_shared_from_another_home(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm import outage

    def on_tick(kind_evidence: list[str], at_ms: int) -> None:
        """Record the provider outage in the tick's home, share it, and leave the hub on its own empty home."""
        monkeypatch.setattr(outage, "HOME", tmp_path / "tick")
        outage.observe("sw", "provider", kind_evidence, at_ms)
        outage.share(rig.store, "sw", rig.clock.now)
        monkeypatch.setattr(outage, "HOME", tmp_path / "hub")

    item, _ = send(rig)
    advance(rig, 1000)
    on_tick(["worker (codex): stream disconnected before completion"], 1100)
    assert outage.open_records("sw") == []
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken"]
    on_tick([], 1100 + W)
    advance(rig, 1000 + 2 * W - 1)
    assert steps(rig, item) == ["woken"]
    advance(rig, 1000 + 2 * W)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("inbox-wake-seat-binding")
def test_unoccupied_seat_waits_for_binding_before_wake_and_escalation(rig: SimpleNamespace) -> None:
    item, _ = send(rig, "eng-1@sw")
    advance(rig, 1000)
    advance(rig, 1000 + W)
    assert steps(rig, item) == []
    rig.inbox.seats.occupy("eng-1@sw", "worker", at=1000 + W)
    advance(rig, 1000 + 2 * W - 1)
    assert steps(rig, item) == []
    advance(rig, 1000 + 2 * W)
    assert steps(rig, item) == ["woken"]


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_stale_expiry_and_duplicate_arrival_preserve_the_next_timer(rig):
    from scripts.events import deadlines

    item, _ = send(rig)
    [arrival] = rig.bus.events.consumer("arrival-proof", "swarm.*.inbox-wake.requested").fetch(10, 0)
    [request] = rig.bus.events.consumer("request-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    advance(rig, 1000)
    rig.reactor.handle(arrival.event)
    rig.reactor.handle(deadlines.expired(request.event))
    rig.reactor.handle(replace(deadlines.expired(request.event), version=99))
    pump(rig)
    assert steps(rig, item) == ["woken"]
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("inbox-wake-arrival-outbox")
def test_pooled_master_arrival_is_recovered_by_the_outbox_and_escalates(rig):
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

    store = RedisStore(rig.inbox.redis)
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1))
    masters = [
        AgentRecord("sw-master-1", "master", "master", seat="master@sw"),
        AgentRecord("sw-master-2", "master", "master", seat="master-2@sw"),
    ]
    for master in masters:
        store.put_agent("sw", master)
        store.seats.occupy(master.seat, master.name, at=1000)
    rig.reactor.store = store
    item = rig.inbox.send("worker", "master@sw", "request to the pool")
    rig.reactor.flush()
    pump(rig)
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["escalated_operator"]
    assert rig.ledger.alert_keys[0][0] == "inbox"


@pytest.mark.feature("inbox-wake-hub-wiring")
def test_configured_hub_routes_arrivals_and_expiry_using_its_clock(rig, monkeypatch):
    from scripts.hub import inbox_wake, registry
    from scripts.hub.runner import HubRunner

    monkeypatch.setattr(inbox_wake, "connect", lambda: rig.reactor.store)
    monkeypatch.setattr("scripts.inbox.bus.time.time_ns", lambda: 999_000_000)
    monkeypatch.setattr(inbox_wake, "HerdrMessenger", lambda: rig.herdr)
    monkeypatch.setattr(inbox_wake, "LedgerClient", lambda service: rig.ledger)
    reactors = registry.configured(rig.bus, clock=lambda: rig.clock.now)
    selected = [reactor for reactor in reactors if reactor.name in {"inbox-wake", "inbox-wake-expiry", "timers"}]
    assert len(selected) == 3
    assert all(reactor.singleton is True for reactor in selected)
    hub = HubRunner(rig.bus, registry.Registry(selected), "hub-one", clock=lambda: rig.clock.now)
    standby = HubRunner(rig.bus, registry.Registry(selected), "hub-two", clock=lambda: rig.clock.now)
    rig.inbox.seats.occupy("eng-1@sw", "worker", at=1000)
    item = rig.inbox.send("sender", "eng-1@sw", "wake through configured hub")
    for _ in range(6):
        hub.run_once(timeout_ms=0)
    assert steps(rig, item) == ["woken"]
    assert standby.run_once(timeout_ms=0) == {
        "timers": ["standby"],
        "inbox-wake": ["standby"],
        "inbox-wake-expiry": ["standby"],
    }
    rig.clock.now += W
    for _ in range(6):
        hub.run_once(timeout_ms=0)
    assert steps(rig, item) == ["woken", "woken"]


@pytest.mark.feature("inbox-wake-hub-wiring")
def test_default_hub_ledger_uses_service_identity_and_stable_timer_namespace(rig):
    from scripts.hub.inbox_wake import InboxWake

    default = InboxWake(rig.bus)
    assert default.ledger.service is True
    item, _ = send(rig)
    key = rig.reactor._key("sw", item.id)
    stored = rig.bus.state("inbox-wake").get(key)
    assert stored is not None


def test_outbox_retry_preserves_every_message_field_and_resolves_the_actual_recipient(rig, monkeypatch):
    from scripts.swarm.naming import NameRegistry

    monkeypatch.setattr(NameRegistry, "slug_of", lambda self, name: "sw" if name == "worker" else "")
    item = rig.inbox.send("sender", "worker", "preserve payload", ref="ledger:1", fyi=True, task="task42")
    rig.reactor.flush()
    [delivery] = rig.bus.events.consumer("payload-proof", "swarm.sw.inbox.*").fetch(10, 0)
    assert delivery.event.data == {
        "id": item.id,
        "sender": "sender",
        "text": "preserve payload",
        "ref": "ledger:1",
        "fyi": True,
        "task": "task42",
    }


def test_outbox_retry_is_bounded_to_thirty_two_messages_per_pass(rig):
    for number in range(33):
        rig.inbox.send("sender", "eng-1@sw", f"request {number}")
    rig.reactor.flush()
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 1
    rig.reactor.flush()
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0


def test_outbox_reuses_the_send_of_an_item_readdressed_after_its_first_send(rig):
    item = rig.inbox.send("sender", "eng-1@sw", "moved request")
    rig.reactor.flush()
    pump(rig)
    seat = rig.bus.events.consumer("moved-proof", "swarm.sw.inbox.*")
    sent = seat.fetch(10, 0)
    for delivery in sent:
        delivery.ack()
    rig.inbox.redirect(item.id, "swarm", "eng-2@sw", "seat moved")
    rig.inbox.seats.occupy("eng-2@sw", "worker", at=1000)
    rig.inbox.redis.sadd(rig.inbox.key("wake-outbox"), item.id)
    for now in range(1001, 1006):
        rig.clock.now = now
        rig.reactor.flush()
    pump(rig)
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0
    assert [delivery.event.key for delivery in sent] == ["eng-1@sw"]
    assert seat.fetch(10, 0) == []
    assert steps(rig, item) == []
    advance(rig, 1000 + W)
    assert steps(rig, item) == ["woken"]
    assert rig.inbox.get(item.id).address == "eng-2@sw"


def test_an_item_readdressed_to_another_swarm_publishes_its_wake_there(rig):
    item = rig.inbox.send("sender", "eng-1@sw", "moved across swarms", ref="ledger:2", task="t9")
    rig.reactor.flush()
    rig.inbox.redis.hset(rig.inbox.key("item", item.id), "address", "eng-1@other")
    rig.inbox.redis.sadd(rig.inbox.key("wake-outbox"), item.id)
    rig.clock.now = 4242
    rig.reactor.flush()
    [delivery] = rig.bus.events.consumer("other-proof", "swarm.other.inbox-wake.requested").fetch(10, 0)
    digest = hashlib.sha256("other\0eng-1@other".encode()).hexdigest()
    assert delivery.event.to_dict() == {
        "id": f"wake-{item.id}-{digest[:16]}",
        "type": "inbox.wake",
        "swarm": "other",
        "entity": "inbox-wake",
        "key": item.id,
        "version": 1,
        "time": 1000,
        "author": "sender",
        "data": {"address": "eng-1@other"},
        "cause": None,
        "schema_version": 1,
    }
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0


def test_outbox_keeps_an_invalid_swarm_address_for_a_later_repair(rig, capsys):
    item = rig.inbox.send("sender", "eng-1@sw.part@elsewhere", "invalid swarm address")
    rig.reactor.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key("wake-outbox")) == {item.id}
    assert f"hub: inbox wake swarm=sw.part@elsewhere item={item.id} skipped: ValueError" in capsys.readouterr().err


def test_an_item_that_fails_every_pass_does_not_hold_back_the_rest(rig):
    bad = rig.inbox.send("sender", "eng-1@sw.part@elsewhere", "invalid swarm address")
    for number in range(3):
        rig.inbox.send("sender", "eng-1@sw", f"request {number}")
    rig.reactor.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key("wake-outbox")) == {bad.id}


@pytest.mark.feature("inbox-wake-skips-an-unopenable-swarm-item")
def test_an_item_whose_swarm_state_cannot_open_does_not_stop_later_worlds(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.events.nats_state import LegacyStateUnowned
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore

    opened = rig.bus.for_swarm

    def for_swarm(swarm: str) -> object:
        if swarm == "legacy":
            raise LegacyStateUnowned("legacy state requires explicit key ownership: swarm 'legacy' bucket 'inbox'")
        return opened(swarm)

    monkeypatch.setattr(rig.bus, "for_swarm", for_swarm)
    monkeypatch.setattr(scope, "member", lambda: True)
    hive = InboxStore(rig.inbox.redis, world="hive")
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "hive" if address == "eng-1@sw" else "")
    healthy = hive.send("sender", "eng-1@sw", "after the poison")
    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    poison = rig.inbox.send("sender", "eng-1@legacy", "poison")
    rig.reactor.flush()
    assert rig.inbox.redis.smembers(rig.inbox.key("wake-outbox")) == {poison.id}
    assert rig.inbox.redis.smembers(hive.key("wake-outbox")) == set()
    [delivery] = rig.bus.events.consumer("poison-proof", "swarm.sw.inbox.*").fetch(10, 0)
    assert delivery.event.data["id"] == healthy.id
    assert (
        f"hub: inbox wake swarm=legacy item={poison.id} skipped: LegacyStateUnowned: "
        "legacy state requires explicit key ownership: swarm 'legacy' bucket 'inbox'"
    ) in capsys.readouterr().err.splitlines()


def test_an_outbox_id_whose_message_is_gone_is_dropped_without_failing_the_pass(rig, monkeypatch):
    from scripts.hive import scope
    from scripts.inbox.store import InboxStore

    monkeypatch.setattr(scope, "member", lambda: False)
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    hive = InboxStore(rig.inbox.redis, world="hive")
    item = rig.inbox.send("sender", "eng-1@sw", "still here")
    rig.inbox.redis.sadd(rig.inbox.key("wake-outbox"), "gone0000000a", "gone0000000b")
    rig.inbox.redis.sadd(hive.key("wake-outbox"), "gone0000000c")
    rig.reactor.flush()
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0
    assert rig.inbox.redis.scard(hive.key("wake-outbox")) == 0
    [delivery] = rig.bus.events.consumer("gone-proof", "swarm.sw.inbox.*").fetch(10, 0)
    assert delivery.event.data["id"] == item.id


@pytest.mark.feature("inbox-wake-timer-cancel")
@pytest.mark.parametrize("state", ["read", "confirmed", "done", "fyi"])
def test_settled_or_information_items_cancel_their_timer(rig, state):
    item = rig.inbox.send("sender", "worker", "request", fyi=state == "fyi")
    SeatInbox(rig.bus, "sw").send(item.address, Message(item.id, item.sender, item.text, fyi=item.fyi))
    pump(rig)
    if state == "read":
        rig.inbox.read(item.id, "worker")
    elif state == "confirmed":
        rig.inbox.deliver(item.id, "worker")
        rig.inbox.confirm(item.id, "worker")
    elif state == "done":
        rig.inbox.close(item.id, "worker", "done", "handled")
    advance(rig, 1000)
    [cancelled] = rig.bus.events.consumer("cancel-proof", "swarm.*.deadline.cancelled").fetch(10, 0)
    assert cancelled.event.data["entity"] == "inbox-wake"
    assert rig.herdr.prompts == []
    assert rig.ledger.alerts == [] and rig.ledger.followups == []


@pytest.mark.feature("inbox-wake-timer-cancel")
def test_a_missing_message_cancels_cleanly(rig):
    SeatInbox(rig.bus, "sw").send("worker", Message("missing", "sender", "request"))
    pump(rig)
    advance(rig, 1000)
    [cancelled] = rig.bus.events.consumer("missing-proof", "swarm.*.deadline.cancelled").fetch(10, 0)
    assert cancelled.event.data["key"] == "missing"
    assert rig.herdr.prompts == []


@pytest.mark.feature("inbox-wake-record-ends")
def test_a_message_disappearing_after_the_open_check_cancels_without_a_wake(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    item, _ = send(rig)
    opened = rig.reactor._open

    def disappear(item_id: str) -> bool:
        was_open = bool(opened(item_id))
        rig.inbox.redis.delete(rig.inbox.key("item", item_id))
        return was_open

    monkeypatch.setattr(rig.reactor, "_open", disappear)
    advance(rig, 1000)
    [cancelled] = rig.bus.events.consumer("vanished-proof", "swarm.*.deadline.cancelled").fetch(10, 0)
    assert cancelled.event.data["key"] == item.id
    assert rig.herdr.prompts == []


@pytest.mark.feature("inbox-wake-timer-cancel")
def test_operator_escalation_cancels_the_timer_with_a_stable_target(rig):
    item, _ = send(rig, "boss")
    [original] = rig.bus.events.consumer("original-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    advance(rig, 1000 + W)
    [cancelled] = rig.bus.events.consumer("completed-proof", "swarm.*.deadline.cancelled").fetch(10, 0)
    assert cancelled.event.key == original.event.key
    assert cancelled.event.data == {"kind": "inbox", "entity": "inbox-wake", "key": item.id, "deadline_ms": None}


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_unknown_expiry_cause_or_version_cannot_advance_a_message(rig):
    from scripts.events import deadlines

    item, _ = send(rig)
    [request] = rig.bus.events.consumer("fence-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    forged = replace(deadlines.expired(request.event), id="forged", cause="wrong", version=99)
    rig.reactor.handle(forged)
    assert steps(rig, item) == []
    assert rig.herdr.prompts == []


@pytest.mark.feature("inbox-wake-unconfirmed-redelivery")
@pytest.mark.parametrize("redelivery", ["1", "1000"])
def test_redelivery_window_uses_the_reactors_environment(rig, redelivery):
    rig.reactor.environ = {"AGENTIHOOKS_INBOX_REDELIVER_S": redelivery}
    item, _ = send(rig)
    rig.inbox.deliver(item.id, "worker")
    advance(rig, 1000)
    requests = rig.bus.events.consumer("redelivery-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    assert requests[-1].event.data["deadline_ms"] == (1000 + W if redelivery == "1" else 1_001_000)
    advance(rig, 1000 + W)
    assert rig.inbox.get(item.id).state == ("pending" if redelivery == "1" else "delivered")
    if redelivery == "1":
        pending = [row for row in rig.inbox.history(item.id) if row.get("reason", "").startswith("redelivered")]
        assert len(pending) == 1
        assert pending[0]["by"] == "inbox"
        assert pending[0]["reason"] == "redelivered: never confirmed inside the redelivery window"


@pytest.mark.feature("inbox-wake-unconfirmed-redelivery")
def test_late_first_expiry_keeps_a_delivery_inside_its_custom_confirmation_window(rig):
    rig.reactor.environ = {"AGENTIHOOKS_INBOX_REDELIVER_S": "1000"}
    item, _ = send(rig)
    rig.inbox.deliver(item.id, "worker")
    advance(rig, 1000 + W)
    assert rig.inbox.get(item.id).state == "delivered"
    assert steps(rig, item) == []
    assert rig.herdr.prompts == []


def test_custom_quiet_window_protects_a_recent_operator_prompt(rig):
    from scripts.swarm import idle

    rig.reactor.environ = {"AGENTIHOOKS_INBOX_QUIET_S": "7"}
    item, _ = send(rig)
    idle.prompted(rig.inbox.redis, "sw", "worker", 999)
    advance(rig, 1000)
    assert rig.herdr.prompts == []
    assert steps(rig, item) == []


def test_finished_panes_are_not_woken(rig):
    agents = rig.reactor.store.agents("sw")
    rig.reactor.store.agents = lambda slug: [replace(agents[0], state="finished"), agents[1]]
    item, _ = send(rig)
    advance(rig, 1000)
    assert rig.herdr.prompts == []
    assert steps(rig, item) == []


@pytest.mark.feature("events-outage-hold-hub-agents")
def test_partial_outage_keeps_the_remaining_window_instead_of_restarting_it(rig):
    from scripts.swarm import outage

    rig.herdr.status["p1"] = "working"
    item, _ = send(rig)
    outage.observe("sw", "provider", ["worker (codex): stream disconnected before completion"], 1100)
    outage.observe("sw", "provider", [], 1100 + W)
    outage.share(rig.store, "sw", rig.clock.now)
    advance(rig, 1000 + W + 100)
    requests = rig.bus.events.consumer("remaining-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    assert requests[-1].event.data["deadline_ms"] == 1000 + 2 * W
    advance(rig, 1000 + 2 * W)
    assert steps(rig, item) == ["escalated_master"]


@pytest.mark.feature("inbox-wake-seat-binding")
def test_seat_binding_mid_window_uses_the_binding_clock(rig: SimpleNamespace) -> None:
    item, _ = send(rig, "eng-1@sw")
    advance(rig, 1000)
    rig.inbox.seats.occupy("eng-1@sw", "worker", at=1000 + W // 2)
    rig.herdr.status["p1"] = "working"
    advance(rig, 1000 + W)
    requests = rig.bus.events.consumer("binding-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    assert requests[-1].event.data["deadline_ms"] == 1000 + W + W // 2
    advance(rig, 1000 + W + W // 2)
    assert steps(rig, item) == ["escalated_master"]


@pytest.mark.feature("inbox-wake-seat-binding")
def test_stopped_swarm_seat_mail_does_not_wait_for_an_unavailable_successor(rig):
    from scripts.swarm.store import RedisStore, SwarmConfig

    store = RedisStore(rig.inbox.redis)
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1, state="stopped"))
    rig.reactor.store = store
    item, _ = send(rig, "eng-1@sw")
    advance(rig, 1000 + W // 2)
    advance(rig, 1000 + W)
    assert rig.ledger.alert_keys[0][0] == "inbox"


def test_inbox_maintenance_keeps_redelivery_actions_from_each_world(rig, monkeypatch):
    from types import SimpleNamespace

    first = SimpleNamespace(pending=lambda: [], redeliver=lambda now, window: [SimpleNamespace(id="first")])
    second = SimpleNamespace(pending=lambda: [], redeliver=lambda now, window: [SimpleNamespace(id="second")])
    monkeypatch.setattr(rig.inbox, "worlds", lambda: [first, second])
    monkeypatch.setattr(wake.addresses, "settle_unresolved", lambda *args: [])
    assert wake.maintenance(rig.inbox, "sw", [], 1000, W) == [
        "redelivered message first",
        "redelivered message second",
    ]


@pytest.mark.feature("inbox-wake-timer-fencing")
def test_non_inbox_deadlines_and_wrong_arrival_entities_are_ignored(rig):
    from scripts.events import deadlines

    item, _ = send(rig)
    [arrival] = rig.bus.events.consumer("wrong-arrival-proof", "swarm.*.inbox-wake.requested").fetch(10, 0)
    [request] = rig.bus.events.consumer("wrong-kind-proof", "swarm.*.deadline.scheduled").fetch(10, 0)
    before = len(rig.bus.events.entries)
    rig.reactor.handle(replace(arrival.event, id="wrong-entity", entity="other", key="other-item"))
    rig.reactor.handle(replace(arrival.event, id="wrong-type", type="execution.changed", key="another-item"))
    expired = deadlines.expired(request.event)
    rig.reactor.handle(replace(expired, data={**expired.data, "kind": "idle"}))
    assert len(rig.bus.events.entries) == before
    assert steps(rig, item) == []


@pytest.mark.feature("inbox-wake-item-dispatch")
@pytest.mark.parametrize("pending", [False, True])
def test_idle_hub_never_sweeps_the_wake_ladder(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, pending: bool, request: pytest.FixtureRequest
) -> None:
    from unittest.mock import Mock, call

    from scripts.hub.registry import Registry
    from scripts.hub.runner import HubRunner
    from scripts.hub.timers import INDEX
    from scripts.inbox import waker

    if pending:
        send(rig)
        advance(rig, 1000)
    scans = []
    for module, name in [(waker, "wake_all"), (wake, "wake_now"), (wake, "wake_pass")]:
        scan = Mock(side_effect=AssertionError("steady state swept the wake ladder"))
        monkeypatch.setattr(module, name, scan)
        scans.append(scan)
    targeted = Mock(wraps=wake.wake_item)
    monkeypatch.setattr(wake, "wake_item", targeted)
    callbacks = Mock(wraps=rig.reactor.handle)
    monkeypatch.setattr(rig.reactor, "handle", callbacks)
    timer_store = Mock(wraps=rig.timers._state)
    monkeypatch.setattr(rig.timers, "_state", timer_store)
    hub = HubRunner(
        rig.bus,
        Registry([rig.reactor.reactor(), rig.reactor.expiry_reactor(), rig.timers.reactor()]),
        "idle-proof",
        clock=lambda: rig.clock.now,
    )
    hub.run_once(timeout_ms=0)
    callbacks.reset_mock()
    timer_store.reset_mock()
    for _ in range(6):
        hub.run_once(timeout_ms=0)
    assert not any(scan.called for scan in scans)
    targeted.assert_not_called()
    callbacks.assert_not_called()
    assert timer_store.mock_calls == [call.get(INDEX)] * 6
    request.node.user_properties.extend(
        [
            ("pending_items", int(pending)),
            ("idle_rounds", 6),
            ("inbox_callbacks", callbacks.call_count),
            ("item_wakes", targeted.call_count),
            ("timer_store_reads", timer_store.get.call_count),
            ("timer_store_other_calls", len(timer_store.mock_calls) - timer_store.get.call_count),
        ]
    )


@pytest.mark.feature("inbox-wake-item-dispatch")
def test_a_due_callback_advances_only_its_item_and_rearms_one_deadline(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.events.envelope import Envelope

    first, _ = send(rig)
    advance(rig, 1000)
    rig.clock.now += 100
    later, _ = send(rig)
    advance(rig, rig.clock.now)
    before = steps(rig, later)
    targeted = Mock(wraps=wake.wake_item)
    monkeypatch.setattr(wake, "wake_item", targeted)
    advance(rig, 1000 + W)
    assert [call.args[5].id for call in targeted.call_args_list] == [first.id]
    assert steps(rig, first) == ["woken", "woken"]
    assert steps(rig, later) == before
    request = rig.reactor.state.get(rig.reactor._key("sw", first.id))
    next_request = Envelope.decode(request.value)
    assert next_request.type == "deadline.scheduled"
    assert next_request.data["key"] == first.id
    assert next_request.data["deadline_ms"] == 1000 + 2 * W


@pytest.mark.feature("inbox-wake")
def test_inbox_wakes_follow_the_timer_hub_delivery_contract(rig: SimpleNamespace) -> None:
    test_production_reactors_drive_wakes_through_hub_delivery(rig)


@pytest.mark.feature("inbox-escalation")
def test_inbox_escalation_follows_the_timer_ladder_contract(rig: SimpleNamespace) -> None:
    test_timer_retries_three_wakes_then_escalates_to_master_and_operator_without_tick(rig)


@pytest.mark.feature("inbox-outage-hold")
def test_inbox_outage_hold_follows_the_timer_window_contract(rig: SimpleNamespace) -> None:
    test_outage_time_is_excluded_before_timer_retry(rig)


@pytest.mark.feature("inbox-seats")
def test_inbox_seat_successors_follow_the_timer_binding_contract(rig: SimpleNamespace) -> None:
    test_seat_binding_mid_window_uses_the_binding_clock(rig)
