import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from time import monotonic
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
        assert drained.wait(10), "cleanup held the wake reader between full batches"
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
        until = monotonic() + 2
        while standby.run_once(timeout_ms=0) == {"inbox-wake": ["standby"]} and monotonic() < until:
            threading.Event().wait(0.001)
        assert guards[0] is False
        held = lease.read(leases, "reactor.inbox-wake")
        assert held is not None and held.holder == "standby"
    finally:
        release.set()
        hosted.stop()
        standby.stop()


@pytest.mark.feature("inbox-wake-cleanup-reader")
def test_main_loop_stop_at_cleanup_completion_releases_the_singleton(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    completed, checking, release = (threading.Event() for _ in range(3))
    cleanup_thread: list[threading.Thread] = []

    class HeldStop(threading.Event):
        def is_set(self) -> bool:
            stopped = super().is_set()
            if cleanup_thread and threading.current_thread() is cleanup_thread[0] and completed.is_set():
                checking.set()
                assert release.wait(10)
            return stopped

    def cleanup(guard: Callable[[], bool]) -> None:
        cleanup_thread.append(threading.current_thread())
        completed.set()

    monkeypatch.setattr(rig.reactor, "flush", cleanup)
    reactor = rig.reactor.reactor()
    hosted = HubRunner(rig.bus, Registry([reactor]), "owner", clock=lambda: rig.clock.now)
    hosted.stopped = HeldStop()
    standby = HubRunner(rig.bus, Registry([reactor]), "standby", clock=lambda: rig.clock.now)
    try:
        hosted.run_once(timeout_ms=0)
        assert checking.wait(10)
        hosted.stop()
        assert standby.run_once(timeout_ms=0) != {"inbox-wake": ["standby"]}
        held = lease.read(rig.bus.state(lease.BUCKET), "reactor.inbox-wake")
        assert held is not None and held.holder == "standby"
    finally:
        release.set()
        hosted.stop()
        standby.stop()


@pytest.mark.feature("hub-stop-waits-for-cleanup")
@pytest.mark.parametrize("at_completion", [False, True])
def test_main_loop_stop_waits_for_cleanup_before_returning(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, at_completion: bool
) -> None:
    entered, release, returned, completed = (threading.Event() for _ in range(4))
    cleanup_threads: list[threading.Thread] = []

    class HeldStop(threading.Event):
        def is_set(self) -> bool:
            stopped = super().is_set()
            if cleanup_threads and threading.current_thread() is cleanup_threads[0] and completed.is_set():
                entered.set()
                assert release.wait(10)
            return stopped

    def cleanup(guard: Callable[[], bool]) -> None:
        cleanup_threads.append(threading.current_thread())
        if at_completion:
            completed.set()
        else:
            entered.set()
            assert release.wait(10)

    monkeypatch.setattr(rig.reactor, "flush", cleanup)
    reactor = rig.reactor.reactor()
    hosted = HubRunner(rig.bus, Registry([reactor]), "owner", clock=lambda: rig.clock.now)
    standby = HubRunner(rig.bus, Registry([reactor]), "standby", clock=lambda: rig.clock.now)

    def stop() -> None:
        try:
            hosted.stop()
        finally:
            returned.set()

    if at_completion:
        hosted.stopped = HeldStop()
    shutdown = threading.Thread(target=stop)
    try:
        hosted.run_once(timeout_ms=0)
        assert entered.wait(10)
        shutdown.start()
        assert hosted.stopped.wait(10)
        assert not returned.wait(0.05), "stop returned while inbox cleanup was still running"
        held = lease.read(rig.bus.state(lease.BUCKET), "reactor.inbox-wake")
        assert held is not None and held.holder == "owner"
        release.set()
        shutdown.join(10)
        assert returned.is_set()
        assert not shutdown.is_alive()
        assert not cleanup_threads[0].is_alive()
        assert standby.run_once(timeout_ms=0) != {"inbox-wake": ["standby"]}
    finally:
        release.set()
        if shutdown.ident is not None:
            shutdown.join(10)
        for thread in cleanup_threads:
            thread.join(10)
        hosted.stop()
        standby.stop()
