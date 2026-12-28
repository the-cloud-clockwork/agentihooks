from dataclasses import replace
from typing import Any

import pytest

from scripts.codex_session import protocol
from scripts.codex_session.binding import STOOD_DOWN
from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.inbox import codex
from scripts.swarm.store import AgentRecord
from tests.inbox.test_codex_pump import APPROVAL, EXECUTION, ME, OWNER, SLUG, THREAD, Rig

pytestmark = pytest.mark.unit

SEAT = f"eng-1@{SLUG}"


class BusRig(Rig):
    def __init__(self):
        from scripts.inbox.bus import SeatFeed

        self.bus_clock = [0]
        self.bus = memory.open_bus(BusConfig(), clock=lambda: self.bus_clock[0])
        self.feed_for = lambda store: SeatFeed(lambda: self.bus, store, ME, THREAD, seat=lambda: SEAT)
        super().__init__()
        self.store.session_id = THREAD

    def new_pump(self):
        binding = codex.Binding(
            self.connection,
            THREAD,
            ME,
            OWNER,
            codex.Transport(self.bindings, SLUG, EXECUTION),
            reconnect=lambda: protocol.Connection(self.server, 5, clock=self.clock),
        )
        timing = codex.Timing(
            clock=self.clock,
            now_ms=lambda: int(self.clock.now * 1000),
            reconcile_s=30,
            sleep=lambda delay: setattr(self.clock, "now", self.clock.now + delay),
        )
        return codex.Pump(self.store, binding, timing, log=self.logged.append, feed=self.feed_for(self.store))


@pytest.fixture
def rig(recovery_deadline):
    return BusRig()


def settled(rig: Any) -> list[str]:
    """Start the pump and let it find nothing; what it reads of its execution and its feed from then on."""
    rig.pump.start()
    rig.pump.step()
    rig.pump.step()
    read: list[str] = []
    require, wait = rig.pump.binding.transport.require, rig.pump.feed.wait

    def required(transport: Any, pipe: Any = None) -> Any:
        read.append("execution")
        return require(pipe)

    def waited(timeout_ms: int) -> bool:
        read.append("feed")
        return wait(timeout_ms)

    rig.patch.setattr(codex.Transport, "require", required)
    rig.patch.setattr(rig.pump.feed, "wait", waited)
    return read


@pytest.fixture
def seated(rig: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    rig.patch = monkeypatch
    return rig


@pytest.mark.feature("codex-idle-look-asks-once")
def test_an_idle_look_reads_neither_the_execution_nor_the_feed(seated: Any) -> None:
    read = settled(seated)
    for _ in range(10):
        seated.pump.step()
    assert read == []


@pytest.mark.feature("codex-idle-look-asks-once")
def test_mail_without_a_bus_delivery_is_submitted_at_the_next_look(seated: Any) -> None:
    settled(seated)
    item = seated.store.send("operator", ME, "hello")
    seated.pump.step()
    assert seated.server.turns[0]["inputs"][0].endswith("\n\nhello")
    assert seated.store.get(item.id).state == "delivered"


@pytest.mark.feature("codex-idle-look-asks-once")
def test_a_replaced_execution_ends_the_pump_at_the_next_look(seated: Any) -> None:
    settled(seated)
    swarm = seated.bindings.store
    swarm.start_execution(SLUG, AgentRecord(swarm.next_name(SLUG, "eng"), "eng", "task", seat=SEAT), EXECUTION)
    with pytest.raises(codex.StaleExecution):
        seated.pump.step()


@pytest.mark.feature("codex-idle-look-asks-once")
@pytest.mark.parametrize("mail", [True, False])
def test_a_stood_down_pump_submits_nothing_and_ends_at_its_reconcile(seated: Any, mail: bool) -> None:
    settled(seated)
    seated.bindings.put(SLUG, replace(seated.record(), state=STOOD_DOWN))
    if mail:
        seated.store.send("alice", ME, "hello")
    else:
        seated.clock.now = seated.pump.next_reconcile
    with pytest.raises(codex.StaleExecution):
        seated.pump.step()
    assert seated.server.turns == []


@pytest.mark.feature("codex-idle-look-asks-once")
def test_mail_held_for_an_approval_keeps_the_looks_quiet_and_goes_once_it_is_resolved(seated: Any) -> None:
    seated.server.begin_elsewhere()
    seated.server.frames.append({"id": 90, "method": APPROVAL, "params": {"threadId": THREAD}})
    read = settled(seated)
    item = seated.store.send("alice", ME, "hello")
    seated.pump.step()
    assert read
    read.clear()
    for _ in range(10):
        seated.pump.step()
    assert read == [] and seated.store.get(item.id).state == "pending"
    seated.server.frames.append({"method": codex.RESOLVED, "params": {"threadId": THREAD, "requestId": 90}})
    seated.pump.step()
    assert seated.store.get(item.id).state == "delivered"


@pytest.mark.feature("codex-idle-look-asks-once")
def test_mail_another_reader_left_unconfirmed_keeps_the_looks_of_the_pump_quiet(seated: Any) -> None:
    seated.store.redis.zadd(seated.store.key("delivered"), {"m-1": 1})
    read = settled(seated)
    for _ in range(10):
        seated.pump.step()
    assert read == []


def test_the_pump_wakes_on_a_bus_delivery_and_confirms_it_once_accepted(rig, monkeypatch):
    """The pump of a login that may not ask what moved."""
    from scripts.inbox.bus import Message, SeatInbox

    monkeypatch.setattr(rig.store.redis.store.records, "_direct", False)
    rig.pump = rig.new_pump()
    waits = []
    real_wait = rig.pump.feed.wait
    rig.pump.feed.wait = lambda timeout_ms: waits.append(timeout_ms) or real_wait(timeout_ms)
    rig.pump.start()
    rig.pump.step()
    assert rig.pump.subscription is None
    item = rig.store.send("alice", ME, "hello")
    rig.pump.step()
    assert rig.server.turns == []
    SeatInbox(rig.bus, SLUG).send(SEAT, Message(item.id, "alice", "hello"))
    rig.pump.step()
    assert rig.server.turns[0]["inputs"][0].endswith("\n\nhello")
    delivered = rig.store.get(item.id)
    assert delivered.state == "delivered"
    assert set(rig.pump.feed.held) == {item.id}
    rig.store.confirm_shown(ME, delivered.updated_at + 1)
    assert rig.pump.feed.settle() == [item.id]
    assert rig.pump.feed.held == {}
    rig.bus_clock[0] += 60_000
    assert SeatInbox(rig.bus, SLUG).consumer(SEAT, "later").fetch(5, 0) == []
    assert set(waits) == {0}


def test_a_bus_failure_leaves_the_pump_on_its_redis_reconcile(rig, monkeypatch):
    from scripts.inbox.bus import SeatConsumer

    def lost(consumer, batch, timeout_ms):
        raise RuntimeError("bus connection lost")

    monkeypatch.setattr(SeatConsumer, "fetch", lost)
    item = rig.store.send("alice", ME, "hello")
    assert rig.run(1) == codex.STOPPED
    assert rig.server.turns[0]["inputs"][0].endswith("\n\nhello")
    assert [line for line in rig.logged if "bus connection lost" in line] == [
        codex.BUS_LOST.format(ME, "bus connection lost")
    ]
    assert rig.record().state == codex.CONNECTED
    assert rig.store.get(item.id).state == "delivered"


def test_main_gives_the_pump_a_feed_for_its_agent_and_execution(monkeypatch):
    import signal
    from types import SimpleNamespace

    from scripts.codex_session.binding import TransportRecord
    from scripts.inbox import store as inbox_store
    from scripts.swarm import store as swarm_store

    record = TransportRecord(EXECUTION, 1, SEAT, ME, "task", "unix:///run/cx/s", thread_id=THREAD)
    asked, pumps = [], []
    inbox = SimpleNamespace()

    class Pump:
        def __init__(self, store, binding, feed=None):
            pumps.append((store, binding, feed))

        def run(self, stop):
            return codex.STOPPED

    monkeypatch.setattr(swarm_store, "connect", lambda: "swarm redis")
    monkeypatch.setattr(inbox_store, "connect", lambda: inbox)
    monkeypatch.setattr(codex, "BindingStore", lambda redis: redis)
    monkeypatch.setattr(codex.Transport, "require", lambda transport: record)
    monkeypatch.setattr(protocol, "connect", lambda path, timeout: ("connection", None))
    monkeypatch.setattr(codex, "feed_for", lambda store, me, session: asked.append((store, me, session)) or "feed")
    monkeypatch.setattr(codex, "Pump", Pump)
    monkeypatch.setattr(signal, "signal", lambda signum, handler: None)
    assert codex.main([SLUG, EXECUTION]) == 0
    assert asked == [(inbox, ME, THREAD)]
    assert inbox.session_id == THREAD
    [(store, binding, feed)] = pumps
    assert (store, feed) == (inbox, "feed")
    assert (binding.recipient, binding.owner, binding.thread_id) == (ME, EXECUTION, THREAD)
