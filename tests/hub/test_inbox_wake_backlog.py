import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts.events.envelope import Envelope
from scripts.hub import lease
from scripts.hub.registry import Registry
from scripts.hub.runner import BATCH, HubRunner
from tests.hub.test_inbox_wake import pump
from tests.hub.test_inbox_wake import rig as rig

pytestmark = [pytest.mark.unit, pytest.mark.feature("inbox-wake-cleanup-reader")]


@pytest.mark.feature("inbox-wake-cleanup-reader")
def test_full_wake_reader_keeps_up_beside_slow_cleanup(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.hub.runner.QUIET_S", 0.001)
    monkeypatch.setattr("scripts.swarm.naming.NameRegistry.slug_of", lambda self, address: "sw")
    entered, release, finished, drained = (threading.Event() for _ in range(4))
    handled: list[str] = []
    passes: list[None] = []
    flush = rig.reactor.flush

    def cleanup(guard: Callable[[], bool]) -> None:
        passes.append(None)
        entered.set()
        assert release.wait(10)
        flush(guard)
        finished.set()

    def handle(event: Envelope) -> None:
        rig.reactor.handle(event)
        handled.append(event.key)
        if len(handled) == BATCH * 3 + 1:
            drained.set()

    monkeypatch.setattr(rig.reactor, "flush", cleanup)
    reactor = replace(rig.reactor.reactor(), handler=handle)
    hosted = HubRunner(rig.bus, Registry([], detached=[reactor]), "owner", clock=lambda: rig.clock.now)
    standby = HubRunner(rig.bus, Registry([reactor]), "standby", clock=lambda: rig.clock.now)
    items = []
    closed = []
    for index in range(BATCH * 3 + 1):
        item = rig.inbox.send("sender", "worker", "request")
        items.append(item)
        if index % 5 == 0:
            rig.inbox.close(item.id, "worker", "done", "handled before arrival")
            closed.append(item)
        event = Envelope(f"backlog-{index}", "inbox.wake", "sw", "inbox-wake", item.id, 1, 1000, "sender", {})
        rig.bus.events.publish("swarm.sw.inbox-wake.requested", event)
        if index < 4:
            rig.bus.events.publish("swarm.sw.inbox-wake.requested", replace(event, id=f"duplicate-{index}"))
    try:
        hosted.run_once(timeout_ms=0)
        assert entered.wait(10)
        assert drained.wait(2), "cleanup held the wake reader between full batches"
        assert not release.is_set()
        assert not finished.is_set()
        assert len(passes) == 1
        assert Counter(handled) == Counter(item.id for item in items)
        assert standby.run_once(timeout_ms=0) == {"inbox-wake": ["standby"]}
        for item in closed:
            assert rig.reactor.state.get(rig.reactor._key("sw", item.id)) is None
        for item in items:
            if item not in closed:
                assert rig.reactor.state.get(rig.reactor._key("sw", item.id)) is not None
        release.set()
        assert finished.wait(10)
        pump(rig)
        for item in closed:
            assert not any(row.get("event") == "woken" for row in rig.inbox.history(item.id))
    finally:
        release.set()
        hosted.stop()
        standby.stop()


@pytest.mark.feature("inbox-wake-cleanup-reader")
def test_stopping_owner_keeps_its_lease_until_cleanup_ends(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.hub.runner.IDLE_S", 0.01)
    entered, release, finished = (threading.Event() for _ in range(3))
    guards: list[bool] = []

    def cleanup(guard: Callable[[], bool]) -> None:
        entered.set()
        assert release.wait(10)
        guards.append(guard())
        finished.set()

    monkeypatch.setattr(rig.reactor, "flush", cleanup)
    reactor = rig.reactor.reactor()
    hosted = HubRunner(rig.bus, Registry([], detached=[reactor]), "owner", clock=lambda: rig.clock.now)
    standby = HubRunner(rig.bus, Registry([reactor]), "standby", clock=lambda: rig.clock.now)
    leases = rig.bus.state(lease.BUCKET)
    try:
        hosted.run_once(timeout_ms=0)
        assert entered.wait(10)
        hosted.stop()
        held = lease.read(leases, "reactor.inbox-wake")
        assert held is not None and held.holder == "owner"
        assert standby.run_once(timeout_ms=0) == {"inbox-wake": ["standby"]}
        release.set()
        assert finished.wait(10)
        for _ in range(1000):
            if standby.run_once(timeout_ms=0) != {"inbox-wake": ["standby"]}:
                break
            threading.Event().wait(0.001)
        else:
            pytest.fail("completed cleanup retained its stopped owner's lease")
        assert guards[0] is False
        held = lease.read(leases, "reactor.inbox-wake")
        assert held is not None and held.holder == "standby"
    finally:
        release.set()
        hosted.stop()
        standby.stop()
