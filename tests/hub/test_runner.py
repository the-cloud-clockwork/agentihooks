import hashlib
import signal
import threading
import time
import urllib.error
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import cli_delegates
from scripts.events import memory, scope
from scripts.events.bus import Bus, StateEntry, StateStore
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.hub import lease, registry, runner
from scripts.swarm import admission_view, ledger_client, redis_grace
from scripts.swarm_ledger import storage
from scripts.swarm_ledger.repository import sqlite
from scripts.tick.adapters import database_ledger

pytestmark = pytest.mark.unit

SUBJECT = "swarm.s.task.t1"
scope_seen: ContextVar[str] = ContextVar("scope_seen", default="")


class Clock:
    def __init__(self):
        self.now = 1_000

    def __call__(self) -> int:
        return self.now


class Recorder:
    def __init__(self, fail: int = 0):
        self.seen: list[tuple[str, int]] = []
        self.fail = fail

    def __call__(self, event: Envelope) -> None:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("handler failed")
        self.seen.append((event.id, event.version))


def event(event_id: str, version: int, key: str = "t1", swarm: str = "s") -> Envelope:
    return Envelope(
        id=event_id,
        type="task.claimed",
        swarm=swarm,
        entity="task",
        key=key,
        version=version,
        time=0,
        author="a",
        data={},
    )


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def bus(clock):
    return memory.open_bus(BusConfig(), clock=clock)


def hub(bus, reactors, holder="a", clock=None):
    return runner.HubRunner(bus, registry.Registry(reactors), holder, clock=clock or Clock(), lease_ttl_ms=100)


def test_the_registry_names_one_durable_consumer_per_reactor():
    declared = registry.Registry(
        [
            registry.Reactor("lifecycle", "swarm.*.task.>", Recorder()),
            registry.Reactor("timers", "swarm.*.timer.>", Recorder()),
        ]
    )
    assert [registry.durable(reactor) for reactor in declared] == ["hub-lifecycle", "hub-timers"]


def test_the_registry_refuses_a_second_reactor_with_the_same_name():
    with pytest.raises(ValueError, match="reactor 'lifecycle' is declared twice"):
        registry.Registry(
            [
                registry.Reactor("lifecycle", "swarm.>", Recorder()),
                registry.Reactor("lifecycle", "swarm.*.task.>", Recorder()),
            ]
        )


@pytest.mark.parametrize("name", ["", "Life", "life cycle", "life.cycle", "-life"])
def test_a_reactor_name_must_be_a_lowercase_token(name):
    with pytest.raises(ValueError, match="reactor name"):
        registry.Reactor(name, "swarm.>", Recorder())


@pytest.mark.parametrize("retry_ms", [[10], (-1,), (1.5,), (True,)])
def test_reactor_retry_delays_must_be_non_negative_integers(retry_ms):
    with pytest.raises(ValueError) as raised:
        registry.Reactor("life", "swarm.>", Recorder(), retry_ms=retry_ms)
    assert str(raised.value) == "reactor 'life' retry delays must be a tuple of non negative integers"
    assert registry.Reactor("life", "swarm.>", Recorder(), retry_ms=(0, 5)).retry_ms == (0, 5)


def test_the_default_registry_declares_reactors():
    assert isinstance(registry.REACTORS, registry.Registry)


def test_a_reactor_handles_each_event_on_its_subject_once(bus):
    handler = Recorder()
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", handler)])
    bus.events.publish(SUBJECT, event("e1", 1))
    bus.events.publish("swarm.s.hive.h1", event("e2", 1))
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"]}
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": []}
    assert handler.seen == [("e1", 1)]


def test_a_repeated_or_older_entity_version_is_acknowledged_without_the_handler(bus):
    handler = Recorder()
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", handler)])
    for event_id, version in (("e1", 2), ("e2", 2), ("e3", 1), ("e4", 3)):
        bus.events.publish(SUBJECT, event(event_id, version))
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled", "skipped", "skipped", "handled"]}
    assert handler.seen == [("e1", 2), ("e4", 3)]


def test_versions_are_tracked_per_swarm_entity_and_key(bus):
    handler = Recorder()
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", handler)])
    bus.events.publish(SUBJECT, event("e1", 4))
    bus.events.publish(SUBJECT, event("e2", 1, key="t2"))
    bus.events.publish("swarm.u.task.t1", event("e3", 1, swarm="u"))
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"] * 3}


def test_each_reactor_keeps_its_own_versions(bus):
    first, second = Recorder(), Recorder()
    hosted = hub(
        bus, [registry.Reactor("lifecycle", "swarm.*.task.>", first), registry.Reactor("page", "swarm.>", second)]
    )
    bus.events.publish(SUBJECT, event("e1", 1))
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"], "page": ["handled"]}
    assert first.seen == second.seen == [("e1", 1)]


def test_two_replicas_share_the_durable_consumer_and_its_versions(bus):
    handler = Recorder()
    reactors = [registry.Reactor("lifecycle", "swarm.*.task.>", handler)]
    one, two = hub(bus, reactors, "a"), hub(bus, reactors, "b")
    bus.events.publish(SUBJECT, event("e1", 1))
    assert one.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"]}
    bus.events.publish(SUBJECT, event("e2", 1))
    assert two.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["skipped"]}
    assert handler.seen == [("e1", 1)]


def test_a_failed_handler_is_redelivered_and_records_no_version(bus, clock):
    handler = Recorder(fail=1)
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", handler)])
    bus.events.publish(SUBJECT, event("e1", 1))
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["failed"]}
    clock.now += registry.RETRY_MS[0]
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"]}
    assert handler.seen == [("e1", 1)]


def test_a_failed_handler_waits_out_its_reactor_backoff(bus, clock):
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", Recorder(fail=2))])
    bus.events.publish(SUBJECT, event("e1", 1))
    first, second = registry.RETRY_MS[:2]
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["failed"]}
    clock.now += first - 1
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": []}
    clock.now += 1
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["failed"]}
    clock.now += second - 1
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": []}
    clock.now += 1
    assert hosted.run_once(batch=10, timeout_ms=0) == {"lifecycle": ["handled"]}


def test_a_reactor_outlasts_the_bus_attempt_cap_by_default(bus, clock):
    failures = BusConfig().queue.max_deliver + 3
    handler = Recorder(fail=failures)
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", handler)])
    bus.events.publish(SUBJECT, event("e1", 1))
    outcomes = []
    for _ in range(failures + 1):
        outcomes += hosted.run_once(batch=10, timeout_ms=0)["lifecycle"]
        clock.now += max(registry.RETRY_MS)
    assert outcomes == ["failed"] * failures + ["handled"]
    assert handler.seen == [("e1", 1)]
    assert registry.REACTOR_POLICY.max_deliver > BusConfig().queue.max_deliver
    default = registry.Reactor("lifecycle", "swarm.>", Recorder())
    assert (default.policy, default.retry_ms) == (registry.REACTOR_POLICY, registry.RETRY_MS)
    assert registry.REACTOR_POLICY.backoff_ms == ()


def test_an_exhausted_reactor_event_is_dead_lettered_with_its_reactor_named(bus, clock):
    reactor = registry.Reactor(
        "lifecycle", "swarm.*.task.>", Recorder(fail=99), policy=QueuePolicy(max_deliver=2), retry_ms=(10,)
    )
    hosted = hub(bus, [reactor])
    original = event("e1", 1)
    bus.events.publish(SUBJECT, original)
    for _ in range(4):
        hosted.run_once(batch=10, timeout_ms=0)
        clock.now += 10
    letters = bus.dead.consumer("dead-reader", "dead.>").fetch(10, 0)
    assert [letter.event.data for letter in letters] == [
        {"event": original.to_dict(), "attempts": 2, "source": "events.hub-lifecycle"}
    ]


def test_the_retry_delay_follows_the_schedule_and_holds_its_last_step():
    assert [runner.retry_delay((10, 20), attempt) for attempt in (1, 2, 3, 4)] == [10, 20, 20, 20]
    assert runner.retry_delay((), 3) == 0


def test_a_singleton_reactor_runs_only_on_the_lease_holder(bus, clock):
    handler = Recorder()
    reactors = [registry.Reactor("timers", "swarm.*.task.>", handler, singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    bus.events.publish(SUBJECT, event("e1", 1))
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["handled"]}
    bus.events.publish(SUBJECT, event("e2", 2))
    assert one.run_once(batch=10, timeout_ms=0) == {"timers": ["standby"]}
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["handled"]}
    assert lease.read(bus.state(lease.BUCKET), "reactor.timers").holder == "b"


@pytest.mark.feature("hub-reader-binds-swarms-at-once")
def test_a_hub_without_the_lease_binds_no_reader_of_a_swarm(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    scoped = memory.open_bus(BusConfig(scoped=True), clock=clock)
    scoped.for_swarm("rig")
    reactors = [registry.Reactor("timers", "swarm.*.task.>", Recorder(), singleton=True)]
    other = lease.Lease(scoped.state(lease.BUCKET), "reactor.timers", "a", 100, clock)
    assert other.acquire()
    standby = hub(scoped, reactors, "b", clock)
    bound: list[str] = []
    bind = scope.ScopedLog.consumer

    def binding(self: Any, durable: str, subject: str, policy: Any = None) -> Any:
        bound.append(durable)
        return bind(self, durable, subject, policy)

    monkeypatch.setattr(scope.ScopedLog, "consumer", binding)
    assert standby.run_once(batch=10, timeout_ms=100) == {"timers": ["standby"]}
    assert bound == []
    assert other.release()
    assert standby.run_once(batch=10, timeout_ms=100) == {"timers": []}
    assert bound == ["hub-timers"]


def test_a_stopped_holder_hands_the_singleton_to_the_other_replica(bus, clock):
    reactors = [registry.Reactor("timers", "swarm.*.task.>", Recorder(), singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    one.run_once(batch=10, timeout_ms=0)
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["standby"]}
    one.stop()
    bus.events.publish(SUBJECT, event("e1", 1))
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["handled"]}


def test_a_lost_singleton_lease_is_taken_over_after_its_expiry(bus, clock):
    reactors = [registry.Reactor("timers", "swarm.*.task.>", Recorder(), singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    one.run_once(batch=10, timeout_ms=0)
    clock.now += 100
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": []}
    assert one.run_once(batch=10, timeout_ms=0) == {"timers": ["standby"]}


def test_a_singleton_lease_lost_inside_a_batch_hands_the_rest_back(bus, clock):
    handler = Recorder()

    def slow(event: Envelope) -> None:
        handler(event)
        clock.now += 100
        lease.Lease(bus.state(lease.BUCKET), "reactor.timers", "b", ttl_ms=100, clock=clock).acquire()

    one = hub(bus, [registry.Reactor("timers", "swarm.*.task.>", slow, singleton=True)], "a", clock)
    two = hub(bus, [registry.Reactor("timers", "swarm.*.task.>", handler, singleton=True)], "b", clock)
    bus.events.publish(SUBJECT, event("e1", 1))
    bus.events.publish(SUBJECT, event("e2", 2))
    bus.events.publish(SUBJECT, event("e3", 3))
    assert one.run_once(batch=10, timeout_ms=0) == {"timers": ["handled", "standby", "standby"]}
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["handled", "handled"]}
    assert handler.seen == [("e1", 1), ("e2", 2), ("e3", 3)]


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_batch_served_side_by_side_keeps_the_events_of_one_entity_in_order(bus: Bus, clock: Clock) -> None:
    together, handler = threading.Barrier(2), Recorder()

    def handle(event: Envelope) -> None:
        if event.version == 1:
            together.wait(timeout=10)
        handler(event)

    reactor = registry.Reactor("timers", "swarm.*.task.>", handle, singleton=True, side_by_side=4)
    for key in ("t1", "t2"):
        for version in (1, 2, 3):
            bus.events.publish(f"swarm.s.task.{key}", event(f"{key}-{version}", version, key))
    assert hub(bus, [reactor], "a", clock).run_once(batch=10, timeout_ms=0) == {"timers": ["handled"] * 6}
    for key in ("t1", "t2"):
        assert [seen for seen in handler.seen if seen[0].startswith(key)] == [(f"{key}-{n}", n) for n in (1, 2, 3)]


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_failed_event_served_side_by_side_is_redelivered_and_the_others_are_handled(bus: Bus, clock: Clock) -> None:
    handler = Recorder()

    def handle(event: Envelope) -> None:
        if event.key == "t1":
            raise RuntimeError("handler failed")
        handler(event)

    reactor = registry.Reactor("timers", "swarm.*.task.>", handle, singleton=True, retry_ms=(), side_by_side=4)
    for key in ("t1", "t2", "t3"):
        bus.events.publish(f"swarm.s.task.{key}", event(key, 1, key))
    one = hub(bus, [reactor], "a", clock)
    assert sorted(one.run_once(batch=10, timeout_ms=0)["timers"]) == ["failed", "handled", "handled"]
    assert sorted(handler.seen) == [("t2", 1), ("t3", 1)]
    assert one.run_once(batch=10, timeout_ms=0) == {"timers": ["failed"]}


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_refused_credential_ends_no_thread_that_serves_side_by_side(bus: Bus, clock: Clock) -> None:
    handler = Recorder()

    def handle(event: Envelope) -> None:
        if event.version < 3:
            raise SystemExit("credential refused")
        assert scope_seen.get() == "caller"
        handler(event)

    reactor = registry.Reactor("timers", "swarm.*.task.>", handle, singleton=True, side_by_side=4)
    for version in (1, 2, 3):
        bus.events.publish(SUBJECT, event(f"e{version}", version))
    token = scope_seen.set("caller")
    try:
        assert hub(bus, [reactor], "a", clock).run_once(batch=10, timeout_ms=0) == {
            "timers": ["failed", "failed", "handled"]
        }
    finally:
        scope_seen.reset(token)
    assert handler.seen == [("e3", 3)]


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_lease_lost_while_events_are_served_side_by_side_hands_the_rest_back(bus: Bus, clock: Clock) -> None:
    handler = Recorder()

    def loses(event: Envelope) -> None:
        handler(event)
        clock.now += 100
        assert lease.Lease(bus.state(lease.BUCKET), "reactor.timers", "b", ttl_ms=100, clock=clock).acquire()

    reactor = registry.Reactor("timers", "swarm.*.task.>", loses, singleton=True, side_by_side=4)
    for version in (1, 2, 3):
        bus.events.publish(SUBJECT, event(f"e{version}", version))
    assert hub(bus, [reactor], "a", clock).run_once(batch=10, timeout_ms=0) == {
        "timers": ["handled", "standby", "standby"]
    }
    two = hub(bus, [registry.Reactor("timers", "swarm.*.task.>", handler, singleton=True)], "b", clock)
    assert two.run_once(batch=10, timeout_ms=0) == {"timers": ["handled", "handled"]}
    assert handler.seen == [("e1", 1), ("e2", 2), ("e3", 3)]


def test_two_replicas_keep_one_reconciler_leader_while_their_passes_outlast_the_lease(bus, clock):
    ran, replicas = [], []

    def slow(guard):
        for _ in range(3):
            clock.now += 40
            for replica in replicas:
                replica.renew()

    def reactors(holder):
        def reconcile(guard):
            if guard():
                ran.append(holder)

        return [
            registry.Reactor("slow", "swarm.*.slow.>", lambda _: None, poll=slow),
            registry.Reactor(
                "reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=reconcile
            ),
        ]

    one, two = hub(bus, reactors("a"), "a", clock), hub(bus, reactors("b"), "b", clock)
    replicas += [one, two]
    passes = [replica.run_once(timeout_ms=0) for _ in range(4) for replica in (one, two)]
    assert clock.now == 1_000 + 8 * 120
    assert ran == ["a"] * 4
    assert passes == [{"slow": [], "reconciler": []}, {"slow": [], "reconciler": ["standby"]}] * 4
    assert lease.read(bus.state(lease.BUCKET), "reactor.reconciler").holder == "a"


def test_renewal_extends_only_the_leases_a_replica_holds(bus, clock):
    reactors = [registry.Reactor("timers", "swarm.*.task.>", Recorder(), singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    two.renew()
    assert lease.read(bus.state(lease.BUCKET), "reactor.timers") is None
    one.run_once(batch=10, timeout_ms=0)
    clock.now += 90
    one.renew()
    two.renew()
    assert lease.read(bus.state(lease.BUCKET), "reactor.timers") == lease.LeaseState("a", clock.now + 100)
    one.stop()
    clock.now += 10
    one.renew()
    assert one.run_once(batch=10, timeout_ms=0) == {"timers": ["standby"]}
    assert lease.read(bus.state(lease.BUCKET), "reactor.timers") == lease.LeaseState("a", 0)


def test_lease_changes_name_the_reactor_and_holder(bus, clock, capsys):
    reactors = [registry.Reactor("timers", "swarm.*.task.>", Recorder(), singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    one.run_once(batch=10, timeout_ms=0)
    one.run_once(batch=10, timeout_ms=0)
    assert capsys.readouterr().out == "timers: lease taken by a\n"
    clock.now += 100
    two.run_once(batch=10, timeout_ms=0)
    one.run_once(batch=10, timeout_ms=0)
    assert capsys.readouterr().out == "timers: lease taken by b\ntimers: lease lost by a\n"
    one.run_once(batch=10, timeout_ms=0)
    assert capsys.readouterr().out == ""


def test_a_failed_lease_renewal_is_logged_and_the_next_one_still_runs(bus, clock, capsys):
    hub_runner = hub(bus, [], "a", clock)
    calls = []

    def renew():
        calls.append(len(calls))
        if len(calls) == 1:
            raise RuntimeError("bus down")

    hub_runner.renew = renew
    runner._renew_leases(hub_runner)
    runner._renew_leases(hub_runner)
    assert calls == [0, 1]
    assert capsys.readouterr().err.startswith("hub: reactor lease renewal failed\nTraceback")


def test_the_lease_keeper_holds_the_lease_while_the_loop_is_blocked(bus, clock):
    reactors = [registry.Reactor("reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True)]
    one, two = hub(bus, reactors, "a", clock), hub(bus, reactors, "b", clock)
    gate, renewed, done = threading.Semaphore(0), threading.Event(), threading.Event()

    def renew():
        if not done.is_set():
            gate.acquire()
        runner._renew_leases(one)
        renewed.set()

    one.run_once(timeout_ms=0)
    keeper = runner.Interval(renew, every=0.001)
    keeper.start()
    seen = []
    for _ in range(5):
        clock.now += 60
        renewed.clear()
        gate.release()
        assert renewed.wait(5)
        seen.append(two.run_once(timeout_ms=0))
    one.stop()
    done.set()
    gate.release()
    keeper.close()
    assert seen == [{"reconciler": ["standby"]}] * 5
    assert clock.now == 1_300


class Counted(Clock):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def __call__(self) -> int:
        self.calls += 1
        return self.now


def _waiting() -> registry.Reactor:
    return registry.Reactor("wait-ends-checks", "swarm.*.checks.completed", lambda _: None, singleton=True)


@pytest.mark.feature("hub-wait-ends-own-loop")
@pytest.mark.parametrize("apart", [False, True], ids=["on the main lane", "on a loop of its own"])
def test_a_held_poll_never_holds_a_wait_end_delivery(bus: Bus, monkeypatch: pytest.MonkeyPatch, apart: bool) -> None:
    monkeypatch.setattr(runner, "QUIET_S", 0.01)
    held, polling, delivered = threading.Event(), threading.Event(), threading.Event()
    pulls = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, poll=_held_at(held, polling))
    ends = replace(_waiting(), handler=lambda _: delivered.set())
    reactors = registry.Registry([] if apart else [pulls], detached=[pulls, ends] if apart else [ends])
    hosted = runner.HubRunner(bus, reactors, "a", clock=Clock(), lease_ttl_ms=100)
    serving = _started(lambda: hosted.run_once(timeout_ms=50))
    try:
        assert polling.wait(10)
        bus.events.publish("swarm.s.checks.completed", event("e1", 1))
        assert delivered.wait(10)
        assert not held.is_set()
    finally:
        held.set()
        hosted.stop()
        assert _ended(serving)


@pytest.mark.feature("hub-wait-ends-own-loop")
@pytest.mark.parametrize("outcome", ["standby", "failed"])
def test_a_loop_rests_the_idle_wait_after_a_standby_or_failed_round_and_ends_at_the_stop(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 60)
    monkeypatch.setattr(runner, "QUIET_S", 0.0)
    if outcome == "standby":
        leader = runner.HubRunner(bus, registry.Registry([_waiting()]), "b", clock=Clock(), lease_ttl_ms=100)
        leader.run_once(timeout_ms=0)

    def poll(_: Callable[[], bool]) -> None:
        raise RuntimeError("the poll failed")

    rounds = Counted()
    ends = replace(_waiting(), poll=poll)
    hosted = runner.HubRunner(bus, registry.Registry(detached=[ends]), "a", clock=rounds, lease_ttl_ms=100)
    reported = list[str]()
    try:
        deadline = time.monotonic() + 10
        while not reported and time.monotonic() < deadline:
            reported = hosted.run_once(timeout_ms=0).get("wait-ends-checks", [])
            time.sleep(0.01)
        time.sleep(0.2)
        assert reported == [outcome]
        assert hosted.run_once(timeout_ms=0) == {}
        assert rounds.calls == 1
    finally:
        assert _ended(_started(hosted.stop))


MAIN_LANE = {
    "inbox-wake": "swarm.*.inbox-wake.requested",
    "claim-lives": "swarm.*.execution.started",
    "hive-loss": "swarm.*.execution.started",
    "lifecycle": "swarm.*.execution.exited",
}
MAIN_SUBJECTS = ("swarm.s.inbox-wake.requested", "swarm.s.execution.started", "swarm.s.execution.exited")


def _held_at(held: threading.Event, polling: threading.Event) -> Callable[[Callable[[], bool]], None]:
    def poll(guard: Callable[[], bool]) -> None:
        polling.set()
        held.wait(60)

    return poll


def _held_reconciler(held: threading.Event, polling: threading.Event) -> registry.Reactor:
    return registry.Reactor(
        "reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=_held_at(held, polling)
    )


def _bounded_pass(hosted: runner.HubRunner) -> dict[str, list[str]]:
    passes: list[dict[str, list[str]]] = []
    serving = threading.Thread(target=lambda: passes.append(hosted.run_once(timeout_ms=50)), daemon=True)
    serving.start()
    serving.join(10)
    assert not serving.is_alive()
    return passes[0]


def _detached_alive() -> bool:
    return any(thread.name == runner.DETACHED_THREAD and thread.is_alive() for thread in threading.enumerate())


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_the_configured_hub_serves_no_reactor_on_the_main_lane(bus: Bus) -> None:
    reactors = registry.configured(bus)
    assert {reactor.name for reactor in reactors} == reactors.detached
    assert {"reconciler", "record-sweep", "timers", "inbox-wake", "hive-loss", "lifecycle"} <= reactors.detached


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_a_held_detached_poll_never_holds_a_main_lane_pass(bus: Bus) -> None:
    held, polling = threading.Event(), threading.Event()
    seen: dict[str, list[str]] = {name: [] for name in MAIN_LANE}
    main = [
        registry.Reactor(name, subject, lambda e, name=name: seen[name].append(e.id), singleton=True)
        for name, subject in MAIN_LANE.items()
    ]
    reactors = registry.Registry(main, detached=[_held_reconciler(held, polling)])
    hosted = runner.HubRunner(bus, reactors, "a", clock=Clock(), lease_ttl_ms=100)
    try:
        _bounded_pass(hosted)
        assert polling.wait(10)
        for n in range(1, 4):
            for subject in MAIN_SUBJECTS:
                bus.events.publish(subject, event(f"{subject}-{n}", n, key=f"k{n}"))
            passes = _bounded_pass(hosted)
            assert {name: passes[name] for name in MAIN_LANE} == {name: ["handled"] for name in MAIN_LANE}
            assert "reconciler" not in passes
        assert all(len(ids) == 3 for ids in seen.values())
        assert sum(thread.name == runner.DETACHED_THREAD for thread in threading.enumerate()) == 1
    finally:
        held.set()
        hosted.stop()


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_stop_ends_the_detached_loop_and_its_outcomes_reach_a_pass(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 60)
    polled = threading.Event()
    reconciler = registry.Reactor(
        "reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=lambda _: polled.set()
    )
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reconciler]), "a", clock=Clock(), lease_ttl_ms=100)
    bus.events.publish("swarm.s.reconcile.requested", event("r1", 1))
    reported: list[str] = []
    deadline = time.monotonic() + 10
    try:
        while "handled" not in reported and time.monotonic() < deadline:
            reported.extend(hosted.run_once(timeout_ms=50).get("reconciler", []))
        assert polled.is_set()
        assert reported[0] == "handled"
        bus.events.publish("swarm.s.reconcile.requested", event("r2", 1, key="t2"))
        deadline = time.monotonic() + 10
        later: list[str] = []
        while "handled" not in later and time.monotonic() < deadline:
            later.extend(hosted.run_once(timeout_ms=50).get("reconciler", []))
        assert later == ["handled"]
        assert _detached_alive()
        assert all(thread.daemon for thread in threading.enumerate() if thread.name == runner.DETACHED_THREAD)
    finally:
        hosted.stop()
    assert not _detached_alive()
    assert lease.read(bus.state(lease.BUCKET), "reactor.reconciler") == lease.LeaseState("a", 0)


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_a_refused_ledger_credential_leaves_a_line_and_the_detached_loop_goes_on(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_ledger.ledger import Unauthenticated

    monkeypatch.setattr(runner, "IDLE_S", 0.001)
    swept = threading.Semaphore(0)

    def refused(_: Callable[[], bool]) -> None:
        raise Unauthenticated("unauthenticated: expired")

    def sweep(_: Callable[[], bool]) -> None:
        swept.release()

    detached = [
        registry.Reactor(name, f"swarm.*.{name}.requested", lambda _: None, singleton=True, poll=poll)
        for name, poll in (("reconciler", refused), ("record-sweep", sweep))
    ]
    hosted = runner.HubRunner(bus, registry.Registry(detached=detached), "a", clock=Clock(), lease_ttl_ms=100)
    try:
        reported = hosted.run_once(timeout_ms=0)
        assert swept.acquire(timeout=10) and swept.acquire(timeout=10)
        for name, outcomes in hosted.run_once(timeout_ms=0).items():
            reported.setdefault(name, []).extend(outcomes)
        assert {*reported["reconciler"]} == {"failed"}
        assert "failed" not in reported.get("record-sweep", [])
    finally:
        hosted.stop()
    assert "unauthenticated: expired" in capsys.readouterr().err


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_a_detached_reactor_on_standby_reports_standby_once_per_pass(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.001)
    reconciler = registry.Reactor("reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True)
    leader = runner.HubRunner(bus, registry.Registry(detached=[reconciler]), "b", clock=Clock(), lease_ttl_ms=100)
    standby = runner.HubRunner(bus, registry.Registry(detached=[reconciler]), "a", clock=Clock(), lease_ttl_ms=100)
    try:
        leader.run_once(timeout_ms=0)
        reported: list[str] = []
        deadline = time.monotonic() + 10
        while not reported and time.monotonic() < deadline:
            time.sleep(0.2)
            reported = standby.run_once(timeout_ms=0).get("reconciler", [])
        assert reported == ["standby"]
    finally:
        standby.stop()
        leader.stop()


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_a_hub_without_detached_reactors_starts_no_detached_loop(bus: Bus) -> None:
    hosted = hub(bus, [registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None)])
    assert hosted.run_once(timeout_ms=0) == {"pulls": []}
    assert not _detached_alive()
    hosted.stop()


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_stop_keeps_the_lease_of_a_detached_poll_still_running(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.01)
    held, polling = threading.Event(), threading.Event()
    pulls = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True)
    reactors = registry.Registry([pulls], detached=[_held_reconciler(held, polling)])
    hosted = runner.HubRunner(bus, reactors, "a", clock=Clock(), lease_ttl_ms=100)
    leases = bus.state(lease.BUCKET)
    try:
        hosted.run_once(timeout_ms=0)
        assert polling.wait(10)
        hosted.stop()
        assert lease.read(leases, "reactor.reconciler") == lease.LeaseState("a", Clock().now + 100)
        assert lease.read(leases, "reactor.pulls") == lease.LeaseState("a", 0)
    finally:
        held.set()


def _doubled(
    declared: registry.Registry,
    polls: dict[str, Callable[[Callable[[], bool]], None]],
    without: str = "",
    handlers: dict[str, registry.Handler] | None = None,
) -> registry.Registry:
    """The reactors of ``declared`` in their own groups, doing nothing but the given polls and handlers."""
    doubles = [
        replace(reactor, handler=(handlers or {}).get(reactor.name, lambda _: None), poll=polls.get(reactor.name))
        for reactor in declared
        if reactor.name != without
    ]
    return registry.Registry(
        [reactor for reactor in doubles if reactor.name not in declared.detached],
        detached=[reactor for reactor in doubles if reactor.name in declared.detached],
    )


def _holder(leases: StateStore, name: str) -> str:
    state = lease.read(leases, f"reactor.{name}")
    return state.holder if state is not None and state.expires_ms else ""


@pytest.mark.wall_clock
@pytest.mark.feature("hub-main-reactors-own-loops")
@pytest.mark.parametrize("slow", ["timers", "readiness", "pulls"])
def test_every_free_lease_of_a_leaving_hub_is_taken_while_another_reactor_is_held(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.05)
    held, polling, ended = threading.Event(), threading.Event(), threading.Event()
    declared = registry.configured(bus)
    singletons = {reactor.name for reactor in declared if reactor.singleton}
    leases = bus.state(lease.BUCKET)
    leaving = runner.HubRunner(bus, _doubled(declared, {}, without=slow), "leaving", clock=Clock(), detach=False)
    leaving.run_once(timeout_ms=0)
    assert {name for name in singletons if _holder(leases, name) == "leaving"} == singletons - {slow}
    staying = runner.HubRunner(bus, _doubled(declared, {slow: _held_at(held, polling)}), "staying", clock=Clock())

    def serve() -> None:
        while not ended.is_set():
            staying.run_once(timeout_ms=0)
            time.sleep(0.01)

    serving = _started(serve)
    try:
        assert polling.wait(10)
        leaving.stop()
        deadline = time.monotonic() + 10
        while (free := {name for name in singletons if _holder(leases, name) != "staying"}) and (
            time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert free == set()
    finally:
        ended.set()
        held.set()
        assert _ended(serving)
        staying.stop()


@pytest.mark.wall_clock
@pytest.mark.feature("hub-wait-ends-own-leases")
@pytest.mark.parametrize("slow", ["its first read", "its first event"])
def test_a_held_wait_end_leaves_no_other_lease_of_a_leaving_hub_without_a_holder(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, slow: str
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.05)
    busy, backlog = "wait-ends-merged", ["e1", "e2", "e3"]
    held, working, ended = threading.Event(), threading.Event(), threading.Event()
    served: list[str] = []

    def hold(at: str) -> None:
        if at == slow:
            working.set()
            held.wait(60)

    def handler(merged: Envelope) -> None:
        hold("its first event")
        served.append(merged.id)

    def reached(state: Callable[[], bool]) -> bool:
        deadline = time.monotonic() + 10
        while not state() and time.monotonic() < deadline:
            time.sleep(0.01)
        return state()

    declared = registry.configured(bus)
    singletons = {reactor.name for reactor in declared if reactor.singleton}
    leases = bus.state(lease.BUCKET)
    leaving = runner.HubRunner(bus, _doubled(declared, {}, without=busy), "leaving", clock=Clock(), detach=False)
    leaving.run_once(timeout_ms=0)
    assert {name for name in singletons if _holder(leases, name) == "leaving"} == singletons - {busy}
    staying = runner.HubRunner(bus, _doubled(declared, {}, handlers={busy: handler}), "staying", clock=Clock())
    consumer = cast(Any, staying)._consumers[busy]
    fetch = consumer.fetch

    def read(batch: int, timeout_ms: int) -> Any:
        hold("its first read")
        return fetch(batch, timeout_ms)

    monkeypatch.setattr(consumer, "fetch", read)
    for name in backlog:
        bus.events.publish("swarm.s.pull.merged", event(name, 1, key=name))

    def serve() -> None:
        while not ended.is_set():
            staying.run_once(timeout_ms=0)
            time.sleep(0.01)

    serving = _started(serve)
    try:
        assert working.wait(10)
        leaving.stop()
        reached(lambda: all(_holder(leases, name) == "staying" for name in singletons))
        assert {name for name in singletons if _holder(leases, name) != "staying"} == set()
        assert served == []
        held.set()
        assert reached(lambda: len(served) >= len(backlog))
        assert served == backlog
    finally:
        ended.set()
        held.set()
        assert _ended(serving)
        staying.stop()


@pytest.mark.feature("hub-main-reactors-own-loops")
def test_stop_gives_back_the_lease_of_an_ended_loop_and_a_working_one_gives_its_own_back_later(
    bus: Bus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.2)
    held, polling = threading.Event(), threading.Event()
    pulls = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True)
    declared = registry.Registry(detached=[_held_reconciler(held, polling), pulls])
    hosted = runner.HubRunner(bus, declared, "a", clock=Clock(), lease_ttl_ms=100)
    leases = bus.state(lease.BUCKET)
    try:
        hosted.run_once(timeout_ms=0)
        assert polling.wait(10)
        deadline = time.monotonic() + 10
        while _holder(leases, "pulls") != "a" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _holder(leases, "pulls") == "a"
        hosted.stop()
        assert lease.read(leases, "reactor.pulls") == lease.LeaseState("a", 0)
        assert lease.read(leases, "reactor.reconciler") == lease.LeaseState("a", Clock().now + 100)
    finally:
        held.set()
    assert all(_ended(thread) for thread in threading.enumerate() if thread.name == runner.DETACHED_THREAD)
    assert lease.read(leases, "reactor.reconciler") == lease.LeaseState("a", 0)


@pytest.mark.feature("hub-stop-bounded-beside-working-wait-end")
def test_a_hub_told_to_stop_never_waits_for_a_wait_end_still_at_work(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.2)
    held, polling = threading.Event(), threading.Event()

    def poll(_: Callable[[], bool]) -> None:
        assert polling.wait(10)
        raise Stop

    ends = replace(_waiting(), poll=_held_at(held, polling))
    pulls = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True, poll=poll)
    hosted = runner.HubRunner(bus, registry.Registry([pulls], detached=[ends]), "a", clock=Clock(), lease_ttl_ms=100)
    leases = bus.state(lease.BUCKET)
    try:
        with pytest.raises(Stop):
            hosted.run_once(timeout_ms=0)
        assert _ended(_started(hosted.stop))
        assert not held.is_set()
        assert lease.read(leases, "reactor.pulls") == lease.LeaseState("a", 0)
        assert lease.read(leases, "reactor.wait-ends-checks") == lease.LeaseState("a", Clock().now + 100)
    finally:
        held.set()
    assert all(_ended(thread) for thread in threading.enumerate() if thread.name == runner.DETACHED_THREAD)
    assert lease.read(leases, "reactor.wait-ends-checks") == lease.LeaseState("a", 0)


@pytest.mark.feature("hub-stop-bounded-beside-working-wait-end")
def test_no_second_hub_does_the_wait_end_a_stopping_hub_is_still_at(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.2)
    held, polling, taken = threading.Event(), threading.Event(), threading.Event()
    beside: list[bool] = []

    def second(_: Callable[[], bool]) -> None:
        beside.append(not held.is_set())
        taken.set()

    def serving(holder: str, poll: Callable[[Callable[[], bool]], None]) -> runner.HubRunner:
        declared = registry.Registry(detached=[replace(_waiting(), poll=poll)])
        return runner.HubRunner(bus, declared, holder, clock=Clock(), lease_ttl_ms=100)

    leaving, taking = serving("a", _held_at(held, polling)), serving("b", second)
    reported = list[str]()
    try:
        leaving.run_once(timeout_ms=0)
        assert polling.wait(10)
        leaving.stop()
        deadline = time.monotonic() + 10
        while not reported and time.monotonic() < deadline:
            reported = taking.run_once(timeout_ms=0).get("wait-ends-checks", [])
            time.sleep(0.01)
        assert reported == ["standby"]
        assert beside == []
        held.set()
        assert taken.wait(10)
        assert not any(beside)
    finally:
        held.set()
        leaving.stop()
        taking.stop()


@pytest.mark.feature("hub-main-reactors-own-loops")
def test_a_loop_goes_on_after_anything_its_reactor_raises(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.001)
    polled = threading.Semaphore(0)

    def poll(_: Callable[[], bool]) -> None:
        polled.release()
        raise KeyboardInterrupt("raised by the reactor")

    reactor = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True, poll=poll)
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reactor]), "a", clock=Clock(), lease_ttl_ms=100)
    reported = list[str]()
    try:
        deadline = time.monotonic() + 10
        while len(reported) < 2 and time.monotonic() < deadline:
            reported.extend(hosted.run_once(timeout_ms=0).get("pulls", []))
            time.sleep(0.01)
        assert reported[:2] == ["failed", "failed"]
        assert polled.acquire(timeout=10) and polled.acquire(timeout=10)
    finally:
        hosted.stop()
    assert "raised by the reactor" in capsys.readouterr().err


class BrokenRest(threading.Event):
    def wait(self, timeout: float | None = None) -> bool:
        raise RuntimeError("the rest of the loop broke")


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.feature("hub-main-reactors-own-loops")
def test_a_loop_that_ends_while_the_hub_runs_says_so_and_gives_its_lease_back(
    bus: Bus, capsys: pytest.CaptureFixture[str]
) -> None:
    reactor = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True)
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reactor]), "a", clock=Clock(), lease_ttl_ms=100)
    hosted.stopped = BrokenRest()
    hosted.run_once(timeout_ms=0)
    assert all(_ended(thread) for thread in threading.enumerate() if thread.name == runner.DETACHED_THREAD)
    hosted.renew()
    assert lease.read(bus.state(lease.BUCKET), "reactor.pulls") == lease.LeaseState("a", 0)
    said = capsys.readouterr()
    assert said.out == "pulls: lease taken by a\n"
    assert "hub: the loop of reactor pulls ended\n" in said.err
    hosted.stop()


@pytest.mark.feature("hub-main-reactors-own-loops")
def test_a_loop_rests_after_a_quiet_round_and_never_after_a_handled_event(
    bus: Bus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "QUIET_S", 60)
    polls = list[int]()
    reactor = registry.Reactor(
        "pulls", "swarm.*.pull.polled", lambda _: None, singleton=True, poll=lambda _: polls.append(1)
    )
    for n in (1, 2):
        bus.events.publish("swarm.s.pull.polled", event(f"e{n}", n, key=f"k{n}"))
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reactor]), "a", clock=Clock(), lease_ttl_ms=100)
    try:
        reported = hosted.run_once(batch=1, timeout_ms=0).get("pulls", [])
        deadline = time.monotonic() + 10
        while len(polls) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.3)
        assert len(polls) == 3
        reported += hosted.run_once(batch=1, timeout_ms=0).get("pulls", [])
        assert reported == ["handled", "handled"]
        assert hosted.run_once(batch=1, timeout_ms=0) == {}
    finally:
        hosted.stop()


@pytest.mark.wall_clock
@pytest.mark.feature("hub-main-reactors-own-loops")
def test_a_quiet_loop_rests_as_long_as_its_round_took(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "QUIET_S", 0.0)
    began, ended = list[float](), list[float]()

    def poll(_: Callable[[], bool]) -> None:
        began.append(time.monotonic())
        time.sleep(0.3)
        ended.append(time.monotonic())

    reactor = registry.Reactor("pulls", "swarm.*.pull.polled", lambda _: None, singleton=True, poll=poll)
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reactor]), "a", clock=Clock(), lease_ttl_ms=100)
    try:
        hosted.run_once(timeout_ms=0)
        deadline = time.monotonic() + 10
        while len(began) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert began[1] - ended[0] >= 0.29
    finally:
        hosted.stop()


class StalledLeases:
    """The lease store, holding the first ``call`` on ``key`` made after it is armed until it is opened."""

    def __init__(self, store: StateStore, key: str) -> None:
        self.store = store
        self.key = key
        self.call = ""
        self.entered, self.opened = threading.Event(), threading.Event()

    def _stall(self, call: str, key: str) -> None:
        if (call, key) == (self.call, self.key) and not self.entered.is_set():
            self.entered.set()
            self.opened.wait(60)

    def get(self, key: str) -> StateEntry | None:
        self._stall("get", key)
        return self.store.get(key)

    def create(self, key: str, value: bytes) -> int:
        return self.store.create(key, value)

    def update(self, key: str, value: bytes, revision: int) -> int:
        self._stall("update", key)
        return self.store.update(key, value, revision)


def _stalled_leases(bus: Bus, monkeypatch: pytest.MonkeyPatch, name: str) -> StalledLeases:
    state = bus.state
    leases = StalledLeases(state(lease.BUCKET), f"reactor.{name}")
    monkeypatch.setattr(bus, "state", lambda bucket: leases if bucket == lease.BUCKET else state(bucket))
    return leases


def _started(call: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread


def _ended(thread: threading.Thread) -> bool:
    thread.join(10)
    return not thread.is_alive()


@pytest.mark.wall_clock
@pytest.mark.feature("hub-lease-lock-bookkeeping")
def test_a_stalled_lease_acquire_never_holds_another_loops_guard(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    leases = _stalled_leases(bus, monkeypatch, "reconciler")
    leases.call = "get"
    timers = registry.Reactor("timers", "swarm.*.task.>", lambda _: None, singleton=True)
    reconciler = registry.Reactor("reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True)
    hosted = runner.HubRunner(
        bus, registry.Registry([timers], detached=[reconciler]), "a", clock=Clock(), lease_ttl_ms=100
    )
    try:
        _bounded_pass(hosted)
        assert leases.entered.wait(10)
        bus.events.publish(SUBJECT, event("e1", 1))
        started = time.monotonic()
        assert _bounded_pass(hosted)["timers"] == ["handled"]
        assert time.monotonic() - started < runner.LEASE_RENEW_S
    finally:
        leases.opened.set()
        hosted.stop()


@pytest.mark.feature("hub-lease-lock-bookkeeping")
def test_a_stalled_guard_never_holds_the_renewal_of_another_lease(bus: Bus, monkeypatch: pytest.MonkeyPatch) -> None:
    leases = _stalled_leases(bus, monkeypatch, "reconciler")
    polled, clock = threading.Event(), Clock()
    timers = registry.Reactor("timers", "swarm.*.task.>", lambda _: None, singleton=True)
    reconciler = registry.Reactor(
        "reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=lambda _: polled.set()
    )
    hosted = runner.HubRunner(
        bus, registry.Registry([timers], detached=[reconciler]), "a", clock=clock, lease_ttl_ms=100
    )
    try:
        assert _bounded_pass(hosted)["timers"] == []
        assert polled.wait(10)
        leases.call = "get"
        assert leases.entered.wait(10)
        clock.now += 50
        assert _ended(_started(hosted.renew))
        assert lease.read(leases.store, "reactor.timers") == lease.LeaseState("a", clock.now + 100)
    finally:
        leases.opened.set()
        hosted.stop()
    assert lease.read(leases.store, "reactor.timers") == lease.LeaseState("a", 0)


class SlowLeases:
    """The lease store, answering each call ``delay_s`` late and naming every lease renewed after its life ended."""

    def __init__(self, store: StateStore, clock: lease.Clock) -> None:
        self.store = store
        self.clock = clock
        self.delay_s = 0.0
        self.late: list[str] = []
        self.renewed: Counter[str] = Counter()

    def get(self, key: str) -> StateEntry | None:
        time.sleep(self.delay_s)
        return self.store.get(key)

    def create(self, key: str, value: bytes) -> int:
        return self.store.create(key, value)

    def update(self, key: str, value: bytes, revision: int) -> int:
        time.sleep(self.delay_s)
        held = lease.read(self.store, key)
        if held is not None and held.expires_ms <= self.clock():
            self.late.append(key)
        self.renewed[key] += 1
        return self.store.update(key, value, revision)


@pytest.mark.wall_clock
@pytest.mark.feature("hub-lease-renewals-side-by-side")
def test_no_held_lease_passes_its_life_on_a_store_that_answers_slowly(
    bus: Bus, monkeypatch: pytest.MonkeyPatch
) -> None:
    ttl_ms, state = 3_000, bus.state
    leases = SlowLeases(state(lease.BUCKET), lease.wall_ms)
    monkeypatch.setattr(bus, "state", lambda bucket: leases if bucket == lease.BUCKET else state(bucket))
    reactors = [
        registry.Reactor(f"reactor-{number:02d}", "swarm.*.task.>", lambda _: None, singleton=True)
        for number in range(18)
    ]
    hosted = runner.HubRunner(bus, registry.Registry(reactors), "a", lease_ttl_ms=ttl_ms)
    hosted.run_once(timeout_ms=0)
    leases.delay_s = 0.1
    keeper = runner.Interval(lambda: runner._renew_leases(hosted), every=ttl_ms / 1000 / 3)
    keeper.start()
    try:
        deadline = time.monotonic() + 20
        while (len(leases.renewed) < 18 or min(leases.renewed.values()) < 2) and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        leases.delay_s = 0.0
        keeper.close()
        hosted.stop()
    assert len(leases.renewed) == 18 and min(leases.renewed.values()) >= 2
    assert leases.late == []


def _reads(store: StateStore, name: str, expires_ms: int) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if lease.read(store, f"reactor.{name}") == lease.LeaseState("a", expires_ms):
            return True
        time.sleep(0.01)
    return False


def _three_leases(bus: Bus, clock: Clock) -> runner.HubRunner:
    reactors = [
        registry.Reactor(name, "swarm.*.task.>", lambda _: None, singleton=True)
        for name in ("first", "second", "third")
    ]
    return hub(bus, reactors, "a", clock)


@pytest.mark.feature("hub-lease-renewals-side-by-side")
def test_a_failed_renewal_names_its_lease_and_costs_no_other(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = Clock()
    hosted = _three_leases(bus, clock)
    hosted.run_once(timeout_ms=0)

    def refuse() -> bool:
        raise RuntimeError("bus down")

    monkeypatch.setattr(hosted._leases["first"], "acquire", refuse)
    clock.now += 50
    hosted.renew()
    store = bus.state(lease.BUCKET)
    kept = [cast(lease.LeaseState, lease.read(store, f"reactor.{name}")) for name in ("first", "second", "third")]
    assert [state.expires_ms - clock.now for state in kept] == [50, 100, 100]
    assert capsys.readouterr().err.startswith("hub: the renewal of lease first failed\nTraceback")


@pytest.mark.feature("hub-lease-renewals-side-by-side")
def test_a_stalled_renewal_never_holds_back_the_next_pass_and_is_named_when_it_ends(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner, "LEASE_RENEW_S", 0.2)
    leases = _stalled_leases(bus, monkeypatch, "first")
    clock = Clock()
    hosted = _three_leases(bus, clock)
    hosted.run_once(timeout_ms=0)
    leases.call = "get"
    try:
        for _ in range(2):
            clock.now += 50
            assert _ended(_started(hosted.renew))
            assert _reads(leases.store, "second", clock.now + 100) and _reads(leases.store, "third", clock.now + 100)
        assert leases.entered.is_set()
    finally:
        leases.opened.set()
        hosted.stop()
    assert "hub: the renewal of lease first took " in capsys.readouterr().err


@pytest.mark.feature("hub-lease-lock-bookkeeping")
def test_a_guard_waits_for_a_renewal_of_its_own_lease_and_loses_nothing(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leases = _stalled_leases(bus, monkeypatch, "timers")
    hosted = hub(bus, [registry.Reactor("timers", "swarm.*.task.>", lambda _: None, singleton=True)])
    assert hosted.run_once(timeout_ms=0) == {"timers": []}
    bus.events.publish(SUBJECT, event("e1", 1))
    leases.call = "update"
    passes: list[dict[str, list[str]]] = []
    try:
        renewing = _started(hosted.renew)
        assert leases.entered.wait(10)
        serving = _started(lambda: passes.append(hosted.run_once(timeout_ms=0)))
        serving.join(0.5)
        assert serving.is_alive()
    finally:
        leases.opened.set()
    assert _ended(renewing) and _ended(serving)
    assert passes == [{"timers": ["handled"]}]
    assert capsys.readouterr().out == "timers: lease taken by a\n"
    hosted.stop()


@pytest.mark.feature("hub-lease-lock-bookkeeping")
def test_stop_during_a_renewal_leaves_the_lease_released(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    leases = _stalled_leases(bus, monkeypatch, "timers")
    hosted = hub(bus, [registry.Reactor("timers", "swarm.*.task.>", lambda _: None, singleton=True)])
    hosted.run_once(timeout_ms=0)
    leases.call = "get"
    try:
        renewing = _started(hosted.renew)
        assert leases.entered.wait(10)
        stopping = _started(hosted.stop)
        stopping.join(0.5)
        assert stopping.is_alive()
    finally:
        leases.opened.set()
    assert _ended(renewing) and _ended(stopping)
    assert lease.read(leases.store, "reactor.timers") == lease.LeaseState("a", 0)
    assert capsys.readouterr().out == "timers: lease taken by a\n"


@pytest.mark.feature("hub-lease-lock-bookkeeping")
def test_stop_never_waits_for_a_stalled_detached_acquire_and_its_poll_never_runs(
    bus: Bus, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner, "IDLE_S", 0.01)
    leases = _stalled_leases(bus, monkeypatch, "reconciler")
    leases.call = "get"
    polled = threading.Event()
    reconciler = registry.Reactor(
        "reconciler", "swarm.*.reconcile.requested", lambda _: None, singleton=True, poll=lambda _: polled.set()
    )
    hosted = runner.HubRunner(bus, registry.Registry(detached=[reconciler]), "a", clock=Clock(), lease_ttl_ms=100)
    try:
        hosted.run_once(timeout_ms=0)
        assert leases.entered.wait(10)
        assert _ended(_started(hosted.stop))
    finally:
        leases.opened.set()
    assert all(_ended(thread) for thread in threading.enumerate() if thread.name == runner.DETACHED_THREAD)
    assert not polled.is_set()
    assert capsys.readouterr().out == ""


@pytest.mark.feature("hub-reconciler-detached-loop")
def test_a_single_pass_hub_serves_its_detached_reactors_inside_the_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    handler = Recorder()
    declared = registry.Registry(detached=[registry.Reactor("reconciler", "swarm.*.task.>", handler, singleton=True)])
    opened = memory.open_bus(BusConfig())
    opened.events.publish(SUBJECT, event("e1", 1))
    monkeypatch.setattr(registry, "configured", lambda bus, source=None: declared)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.delenv("AGENTIHOOKS_BUS_URL", raising=False)
    monkeypatch.setenv("HOSTNAME", "hub-0")
    from scripts.hive import buckets

    monkeypatch.setattr(buckets, "provision", lambda bus: None)
    built: list[dict[str, Any]] = []
    hosted = runner.HubRunner
    monkeypatch.setattr(runner, "HubRunner", lambda *args, **options: built.append(options) or hosted(*args, **options))
    assert runner.main(["run", "--once"]) == 0
    assert built == [{"detach": False, "free": None}]
    assert handler.seen == [("e1", 1)]
    assert "reconciler: handled\n" in capsys.readouterr().out
    assert not _detached_alive()


def test_a_running_hub_keeps_its_leases_on_a_scheduled_interval(monkeypatch, hive):
    kept = []

    class Keeper:
        def __init__(self, callback, *, every):
            kept.append(self)
            self.callback, self.every, self.events = callback, every, []

        def start(self):
            self.events.append("start")

        def close(self):
            self.events.append("close")

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "Interval", Keeper)
    monkeypatch.setattr(runner.HubRunner, "run_once", stop_after(iter([{"page": ["handled"]}])))
    renewed = []
    monkeypatch.setattr(runner.HubRunner, "renew", lambda self: renewed.append(self))
    with pytest.raises(Stop):
        runner.main(["run"])
    [keeper] = kept
    assert keeper.every == 5.0
    assert keeper.events == ["start", "close"]
    keeper.callback()
    [renewed_hub] = renewed
    assert renewed_hub.stopped.is_set()


def test_a_single_pass_hub_starts_no_lease_keeper(monkeypatch, hive):
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "Interval", lambda *args, **kwargs: pytest.fail("a single pass started a keeper"))
    monkeypatch.setattr(runner.HubRunner, "run_once", lambda self: {"page": ["handled"]})
    assert runner.main(["run", "--once"]) == 0


@pytest.mark.feature("hub-thread-switch-interval")
def test_a_hub_shortens_the_thread_switch_interval_before_it_answers_claims(
    monkeypatch: pytest.MonkeyPatch, hive: object
) -> None:
    import sys

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner.HubRunner, "run_once", lambda self: {"page": ["handled"]})
    serving: list[float] = []
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter, free: serving.append(sys.getswitchinterval()))
    sys.setswitchinterval(0.005)
    assert runner.main(["run", "--once"]) == 0
    assert serving == [pytest.approx(0.0005)]


@pytest.mark.feature("hub-serving-readiness")
@pytest.mark.parametrize("stale", [True, False])
def test_the_hub_marks_itself_serving_only_after_its_slots_and_exits_responders_subscribe(
    monkeypatch: pytest.MonkeyPatch, hive: Any, tmp_path: Path, stale: bool
) -> None:
    mark = tmp_path / "hub.serving"
    if stale:
        mark.touch()
    seen = []
    monkeypatch.setenv("AGENTIHOOKS_HUB_SERVING_FILE", str(mark))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter, free: seen.append(("slots", mark.exists())))
    monkeypatch.setattr(runner.exits, "serve", lambda bus: seen.append(("exits", mark.exists())))
    monkeypatch.setattr(runner.master_grants, "serve", lambda bus: seen.append(("grants", mark.exists())))
    monkeypatch.setattr(runner.HubRunner, "run_once", lambda self: {"page": ["handled"]})
    assert runner.main(["run", "--once"]) == 0
    assert seen == [("slots", False), ("exits", False), ("grants", False)]
    assert mark.is_file()


def _hub_opening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opening: Callable[[float], dict[str, str]]
) -> tuple[Path, list[str]]:
    """Set up one pass of a hub whose bus opens its swarms through OPENING; the serving file and what subscribed."""
    mark = tmp_path / "hub.serving"
    subscribed: list[str] = []
    opened: Any = memory.open_bus(BusConfig())
    opened.open_swarms = opening
    monkeypatch.setenv("AGENTIHOOKS_HUB_SERVING_FILE", str(mark))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter, free: subscribed.append("slots"))
    monkeypatch.setattr(runner.exits, "serve", lambda bus: subscribed.append("exits"))
    monkeypatch.setattr(runner.master_grants, "serve", lambda bus: subscribed.append("grants"))
    monkeypatch.setattr(runner.HubRunner, "run_once", lambda self: {"page": ["handled"]})
    return mark, subscribed


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_hub_is_not_ready_until_its_slowly_opening_bus_is_open(
    monkeypatch: pytest.MonkeyPatch, hive: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[list[str], bool, float]] = []

    def slowly(within_s: float) -> dict[str, str]:
        time.sleep(0.2)
        seen.append((list(subscribed), mark.exists(), within_s))
        return {}

    mark, subscribed = _hub_opening(monkeypatch, tmp_path, slowly)
    assert runner.main(["run", "--once"]) == 0
    assert seen == [(["slots", "exits", "grants"], False, 20.0)]
    assert mark.is_file()
    assert "hub: opened the bus of every swarm in " in capsys.readouterr().err


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_a_swarm_that_stays_closed_is_named_and_the_hub_becomes_ready(
    monkeypatch: pytest.MonkeyPatch, hive: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mark, _ = _hub_opening(monkeypatch, tmp_path, lambda within_s: {"stuck": "TimeoutError: no answer"})
    assert runner.main(["run", "--once"]) == 0
    assert mark.is_file()
    said = capsys.readouterr().err
    assert "hub: the bus of swarm 'stuck' is not open yet: TimeoutError: no answer\n" in said
    assert "hub: swarms not open after " in said and " seconds: 1\n" in said
    assert "every swarm" not in said


@pytest.mark.feature("hub-names-its-start-steps")
def test_a_hub_names_the_seconds_of_each_step_of_its_start(
    monkeypatch: pytest.MonkeyPatch, hive: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = [100.0]

    def opening(within_s: float) -> dict[str, str]:
        clock[0] += 13
        return {}

    def provisioned(bus: Any) -> None:
        clock[0] += 20

    _hub_opening(monkeypatch, tmp_path, opening)
    monkeypatch.setattr(runner.buckets, "provision", provisioned)
    monkeypatch.setattr(runner, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runner, "process_start", lambda: 95.5)
    assert runner.main(["run", "--once"]) == 0
    said = capsys.readouterr().err
    steps = "load=4.5 login=0.0 bus=0.0 buckets=20.0 copies=0.0 answers=0.0 swarms=13.0"
    assert said.count(f"hub: ready 37.5 seconds after its process began: {steps}\n") == 1


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_an_opening_that_fails_as_a_whole_leaves_the_hub_ready(
    monkeypatch: pytest.MonkeyPatch, hive: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def fails(within_s: float) -> dict[str, str]:
        raise RuntimeError("the swarms are not listed")

    mark, _ = _hub_opening(monkeypatch, tmp_path, fails)
    assert runner.main(["run", "--once"]) == 0
    assert mark.is_file()
    said = capsys.readouterr().err
    assert "hub: the swarms are not opened before the first read\n" in said
    assert "RuntimeError: the swarms are not listed" in said


def test_the_hub_command_runs_the_registry_once_on_the_configured_bus(monkeypatch, capsys):
    handler = Recorder()
    declared = registry.Registry([registry.Reactor("lifecycle", "swarm.*.task.>", handler, singleton=True)])
    opened = memory.open_bus(BusConfig())
    opened.events.publish(SUBJECT, event("e1", 1))

    def configured(bus: Any, source: Any = None) -> registry.Registry:
        assert (bus, source) == (opened, None)
        return declared

    monkeypatch.setattr(registry, "configured", configured)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened if config == BusConfig(backend="memory") else None)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.delenv("AGENTIHOOKS_BUS_URL", raising=False)
    monkeypatch.setenv("HOSTNAME", "hub-0")
    passes = []
    run_once = runner.HubRunner.run_once

    def once(self):
        if passes:
            raise Stop
        passes.append(run_once(self))
        return passes[-1]

    monkeypatch.setattr(runner.HubRunner, "run_once", once)
    from scripts.hive import buckets

    provisioned = []
    monkeypatch.setattr(buckets, "provision", provisioned.append)
    previous = signal.getsignal(signal.SIGTERM)
    leases = opened.state(lease.BUCKET)
    assert runner.main(["run", "--once"]) == 0
    assert provisioned == [opened]
    assert handler.seen == [("e1", 1)]
    assert capsys.readouterr().out == "lifecycle: lease taken by hub-0\nlifecycle: handled\n"
    assert lease.read(leases, "reactor.lifecycle") == lease.LeaseState("hub-0", 0)
    assert signal.getsignal(signal.SIGTERM) is previous


def test_the_hub_command_refuses_an_unknown_action(capsys):
    with pytest.raises(SystemExit):
        runner.main(["stop"])
    assert "usage: agentihooks hub" in capsys.readouterr().err


def test_sigterm_ends_the_hub_with_143_and_releases_its_leases(monkeypatch):
    def terminate(event: Envelope) -> None:
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        raise Stop

    declared = registry.Registry([registry.Reactor("timers", "swarm.*.task.>", terminate, singleton=True)])
    opened = memory.open_bus(BusConfig())
    opened.events.publish(SUBJECT, event("e1", 1))

    def configured(bus: Any, source: Any = None) -> registry.Registry:
        assert bus is opened
        return declared

    monkeypatch.setattr(registry, "configured", configured)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setenv("HOSTNAME", "hub-1")
    leases = opened.state(lease.BUCKET)
    with pytest.raises(SystemExit) as stopped:
        runner.main(["run"])
    assert stopped.value.code == 143
    assert lease.read(leases, "reactor.timers") == lease.LeaseState("hub-1", 0)


class Stop(BaseException):
    pass


@pytest.mark.feature("hub-and-webhook-stop-cleanly-on-interrupt")
def test_sigint_during_a_pass_ends_the_hub_with_0_and_releases_its_leases(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(event: Envelope) -> None:
        signal.raise_signal(signal.SIGINT)
        raise Stop

    declared = registry.Registry([registry.Reactor("timers", "swarm.*.task.>", interrupt, singleton=True)])
    opened = memory.open_bus(BusConfig())
    opened.events.publish(SUBJECT, event("e1", 1))

    def configured(bus: Any, source: Any = None) -> registry.Registry:
        assert bus is opened
        return declared

    monkeypatch.setattr(registry, "configured", configured)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setenv("HOSTNAME", "hub-1")
    leases = opened.state(lease.BUCKET)
    terminate = signal.getsignal(signal.SIGTERM)
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        try:
            code: object = runner.main(["run"])
        except SystemExit as exited:
            code = exited.code
        except KeyboardInterrupt:
            code = "KeyboardInterrupt escaped the hub command"
        interrupted = signal.getsignal(signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert code == 0
    assert lease.read(leases, "reactor.timers") == lease.LeaseState("hub-1", 0)
    assert "Traceback" not in capsys.readouterr().err
    assert interrupted is signal.default_int_handler
    assert signal.getsignal(signal.SIGTERM) is terminate


def test_the_hub_loop_idles_only_after_a_pass_with_every_reactor_on_standby(monkeypatch):
    passes = iter([{"page": ["handled"]}, {"page": ["standby"]}, {"page": []}])

    def run_once(self):
        try:
            return next(passes)
        except StopIteration:
            raise Stop from None

    slept = []
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", slept.append)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert slept == [runner.IDLE_S]


@pytest.mark.feature("hub-wait-ends-own-loop")
def test_the_hub_loop_idles_after_a_pass_in_which_a_reactor_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    passes = iter([{"page": ["handled"], "pulls": ["failed"]}, {"page": ["handled"], "pulls": []}])

    def run_once(self: runner.HubRunner) -> dict[str, list[str]]:
        try:
            return next(passes)
        except StopIteration:
            raise Stop from None

    slept: list[float] = []
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", slept.append)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert slept == [runner.IDLE_S]


def _busy() -> Exception:
    from scripts.storage.errors import StoreRefused

    return StoreRefused("nats: insufficient resources")


def _refused() -> Exception:
    from scripts.storage.errors import StoreGone

    return StoreGone("Error 111 connecting to redis:6379. Connection refused.")


@pytest.mark.feature("hub-idle-wait-rides-out-redis-outage")
@pytest.mark.parametrize("refusal", [_busy, _refused], ids=["busy", "connection"])
def test_the_hub_waits_out_a_redis_refusal_of_its_idle_wait_on_the_local_clock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], refusal: Callable[[], Exception]
) -> None:
    passes = iter([{"page": ["standby"]}, {"page": ["standby"]}])
    ran: list[dict[str, list[str]]] = []

    def run_once(self: runner.HubRunner) -> dict[str, list[str]]:
        try:
            outcome = next(passes)
        except StopIteration:
            raise Stop from None
        ran.append(outcome)
        return outcome

    def refused_wait(seconds: float) -> None:
        raise refusal()

    slept: list[float] = []
    monkeypatch.delenv(redis_grace.GRACE_ENV, raising=False)
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", refused_wait)
    monkeypatch.setattr(runner, "sleep", slept.append, raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert len(ran) == 2
    assert slept == [runner.IDLE_S, runner.IDLE_S]
    assert "Redis grace window" in capsys.readouterr().err


@pytest.mark.feature("hub-idle-wait-rides-out-redis-outage")
def test_a_redis_refusal_of_the_idle_wait_past_the_grace_window_still_ends_the_hub(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.storage.errors import StoreRefused

    def run_once(self: runner.HubRunner) -> dict[str, list[str]]:
        return {"page": ["standby"]}

    def busy_wait(seconds: float) -> None:
        raise _busy()

    slept: list[float] = []
    monkeypatch.setenv(redis_grace.GRACE_ENV, "0")
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", busy_wait)
    monkeypatch.setattr(runner, "sleep", slept.append, raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(StoreRefused):
        runner.main(["run"])
    assert slept == []


@pytest.mark.feature("hub-idle-wait-rides-out-redis-outage")
def test_an_answered_idle_wait_ends_the_redis_outage_so_a_later_refusal_opens_a_new_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    moments = iter([0.0, 8.0, 16.0])
    answers = iter([_busy(), None, _busy()])
    passes = iter([{"page": ["standby"]}] * 3)

    def run_once(self: runner.HubRunner) -> dict[str, list[str]]:
        try:
            return next(passes)
        except StopIteration:
            raise Stop from None

    def wait(seconds: float) -> None:
        now[0] = next(moments)
        answer = next(answers)
        if answer is not None:
            raise answer

    slept: list[float] = []
    monkeypatch.setattr(redis_grace.Outage, "from_environ", lambda: redis_grace.Outage(10.0, clock=lambda: now[0]))
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", wait)
    monkeypatch.setattr(runner, "sleep", slept.append, raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert slept == [runner.IDLE_S, runner.IDLE_S]


@pytest.mark.feature("hub-idle-wait-rides-out-redis-outage")
def test_a_pass_that_handles_work_ends_the_redis_outage_so_a_later_refusal_opens_a_new_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    moments = iter([0.0, 16.0])
    passes = iter([{"page": ["standby"]}, {"page": ["handled"]}, {"page": ["standby"]}])

    def run_once(self: runner.HubRunner) -> dict[str, list[str]]:
        try:
            return next(passes)
        except StopIteration:
            raise Stop from None

    def busy_wait(seconds: float) -> None:
        now[0] = next(moments)
        raise _busy()

    slept: list[float] = []
    monkeypatch.setattr(redis_grace.Outage, "from_environ", lambda: redis_grace.Outage(10.0, clock=lambda: now[0]))
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(runner, "scheduled_wait", busy_wait)
    monkeypatch.setattr(runner, "sleep", slept.append, raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert slept == [runner.IDLE_S, runner.IDLE_S]


@pytest.fixture
def hive(monkeypatch):
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setenv("AGENTIHOOKS_CONTROLLER_CREDENTIAL", "")
    monkeypatch.setenv("HOSTNAME", "hub-0")
    monkeypatch.setattr(runner, "open_bus", lambda config: memory.open_bus(BusConfig()))
    monkeypatch.setattr(runner, "scheduled_wait", lambda seconds: None)
    return redis


def stop_after(passes):
    def run_once(self):
        try:
            return next(passes)
        except StopIteration:
            raise Stop from None

    return run_once


@pytest.mark.feature("hub-service-credential-renewal-survives-wait-failure")
def test_a_hub_with_a_remote_ledger_writes_as_its_own_service_and_renews_that_credential(monkeypatch, hive):
    import json
    import os

    from scripts.hive import auth

    renewed = []
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("LEDGER_URL", "https://ledger.example")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_DATABASE_URL", "postgresql://ledger@shared/ledger")
    monkeypatch.setattr(runner, "_renewal", lambda redis, credential: renewed.append((redis, credential)))
    monkeypatch.setattr(runner.HubRunner, "run_once", stop_after(iter([{"page": ["handled"]}])))
    with pytest.raises(Stop):
        runner.main(["run"])
    credential = os.environ["AGENTIHOOKS_CONTROLLER_CREDENTIAL"]
    assert credential.startswith("hub-hub-0.")
    assert auth.controller(hive, credential)
    assert renewed == [(hive, credential)]
    record = json.loads(auth._store(hive).get(auth._service_key("hub-hub-0")).value)
    assert 0 < record["expires"] - auth.time.time() <= auth.SERVICE_TTL_S


@pytest.mark.feature("hub-service-credential-renewal-survives-wait-failure")
def test_the_renewal_loop_renews_every_keep_interval_past_a_failed_renewal(monkeypatch, hive, capsys):
    import json

    from scripts.hive import auth
    from scripts.storage.errors import StoreGone as RedisDown

    credential = auth.issue_service(hive, "hub-a")
    store, key = auth._store(hive), auth._service_key("hub-a")
    auth.hive_state.amend(store, key, lambda _: None)
    assert not auth.controller(hive, credential)
    keep_service = auth.keep_service
    calls, waits = [], []

    def flaky(redis, kept):
        calls.append(kept)
        if len(calls) == 1:
            raise RedisDown("down")
        keep_service(redis, kept)

    def wait(seconds):
        waits.append(seconds)
        if len(waits) > 2:
            raise Stop

    monkeypatch.setattr(auth, "keep_service", flaky)
    monkeypatch.setattr(runner, "scheduled_wait", wait)
    with pytest.raises(Stop):
        runner._renew_forever(hive, credential)
    assert waits == [runner.KEEP_S] * 3
    assert calls == [credential, credential]
    assert auth.controller(hive, credential)
    assert 0 < json.loads(store.get(key).value)["expires"] - auth.time.time() <= auth.SERVICE_TTL_S
    assert capsys.readouterr().err.startswith("hub: service credential renewal failed\nTraceback")


def _silent() -> Exception:
    from scripts.storage.errors import StoreSilent

    return StoreSilent("nats did not answer in time")


def _unreachable() -> Exception:
    return OSError(113, "No route to host")


@pytest.mark.feature("hub-service-credential-renewal-survives-wait-failure")
@pytest.mark.parametrize("failure", [_refused, _silent, _unreachable], ids=["connection", "silent", "os"])
def test_the_renewal_loop_keeps_renewing_after_its_timer_wait_raises(
    monkeypatch: pytest.MonkeyPatch,
    hive: Any,
    capsys: pytest.CaptureFixture[str],
    failure: Callable[[], Exception],
) -> None:
    from scripts.hive import auth

    credential = auth.issue_service(hive, "hub-a")
    store, key = auth._store(hive), auth._service_key("hub-a")
    auth.hive_state.amend(store, key, lambda _: None)
    assert not auth.controller(hive, credential)
    keep_service = auth.keep_service
    steps: list[tuple[str, object]] = []
    answers = iter([failure(), None])

    def wait(seconds: float) -> None:
        steps.append(("wait", seconds))
        answer = next(answers, Stop())
        if answer is not None:
            raise answer

    def slept(seconds: float) -> None:
        steps.append(("sleep", seconds))

    def keep(redis: Any, kept: str) -> None:
        steps.append(("keep", kept))
        keep_service(redis, kept)

    monkeypatch.setattr(runner, "scheduled_wait", wait)
    monkeypatch.setattr(runner, "sleep", slept, raising=False)
    monkeypatch.setattr(auth, "keep_service", keep)
    with pytest.raises(Stop):
        runner._renew_forever(hive, credential)
    assert steps == [
        ("wait", runner.KEEP_S),
        ("sleep", runner.KEEP_S),
        ("keep", credential),
        ("wait", runner.KEEP_S),
        ("keep", credential),
        ("wait", runner.KEEP_S),
    ]
    assert auth.controller(hive, credential)
    assert capsys.readouterr().err.startswith("hub: service credential renewal wait failed\nTraceback")


@pytest.mark.feature("hub-service-credential-renewal-survives-wait-failure")
def test_the_renewal_runs_on_a_daemon_thread(monkeypatch, hive):
    import threading

    started = threading.Event()

    def renew(redis, credential):
        assert (redis, credential) == (hive, "hub-a.t")
        started.set()

    monkeypatch.setattr(runner, "_renew_forever", renew)
    thread = runner._renewal(hive, "hub-a.t")
    assert started.wait(5)
    assert thread.daemon


def test_a_hub_with_a_local_ledger_issues_no_service_credential(monkeypatch, hive):
    import os

    from scripts.swarm import store

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(store, "redis_client", lambda: pytest.fail("a local hub touched Redis"))
    monkeypatch.setattr(runner.HubRunner, "run_once", stop_after(iter([{"page": ["handled"]}])))
    with pytest.raises(Stop):
        runner.main(["run"])
    assert os.environ["AGENTIHOOKS_CONTROLLER_CREDENTIAL"] == ""


def test_a_failed_handler_names_its_reactor_and_event_on_stderr(bus, capsys):
    hosted = hub(bus, [registry.Reactor("lifecycle", "swarm.*.task.>", Recorder(fail=1))])
    bus.events.publish(SUBJECT, event("e1", 1))
    hosted.run_once(batch=10, timeout_ms=0)
    err = capsys.readouterr().err
    assert err.startswith("hub: reactor lifecycle failed on event e1\n")
    assert "RuntimeError: handler failed" in err


def test_the_handled_key_names_reactor_entity_and_a_digest_of_swarm_and_key():
    reactor = registry.Reactor("lifecycle", "swarm.>", Recorder())
    digest = hashlib.sha256(b"s\0t1").hexdigest()
    assert runner.handled_key(reactor, event("e1", 1)) == f"lifecycle.task.{digest}"


def test_handled_versions_live_in_the_versions_bucket(bus):
    reactor = registry.Reactor("lifecycle", "swarm.*.task.>", Recorder())
    hosted = hub(bus, [reactor])
    bus.events.publish(SUBJECT, event("e1", 3))
    hosted.run_once(batch=10, timeout_ms=0)
    assert bus.state(runner.VERSIONS).get(runner.handled_key(reactor, event("e1", 3))).value == b"3"


def test_record_raises_the_version_and_never_lowers_or_rewrites_it(bus):
    store = bus.state(runner.VERSIONS)
    runner.record(store, "k", 2)
    runner.record(store, "k", 5)
    revision = store.get("k").revision
    runner.record(store, "k", 5)
    runner.record(store, "k", 4)
    assert store.get("k") == StateEntry("k", b"5", revision)


class Contended:
    def __init__(self, store, rival: int):
        self.store = store
        self.rival = rival

    def get(self, key):
        entry = self.store.get(key)
        if self.rival:
            version, self.rival = self.rival, 0
            runner.record(self.store, key, version)
        return entry

    def create(self, key, value):
        return self.store.create(key, value)

    def update(self, key, value, revision):
        return self.store.update(key, value, revision)


@pytest.mark.parametrize(("rival", "kept"), [(3, b"7"), (9, b"9")])
def test_record_retries_a_lost_compare_and_set_and_keeps_the_higher_version(bus, rival, kept):
    store = bus.state(runner.VERSIONS)
    runner.record(store, "k", 1)
    runner.record(Contended(store, rival), "k", 7)
    assert store.get("k").value == kept


def test_the_hub_command_is_a_delegated_cli():
    assert cli_delegates.delegated_cli(["hub", "run"]) is runner.main


def test_scoped_delivery_provisions_the_event_view_before_the_handler(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.hive import buckets

    bus = memory.open_bus(BusConfig(scoped=True))
    own = bus.for_swarm("s")
    provision = Mock()
    monkeypatch.setattr(buckets, "provision", provision)
    handler = Mock()
    reactor = registry.Reactor("scoped", "swarm.>", handler)
    hub = runner.HubRunner(bus, registry.Registry([]), "hub")
    delivery = SimpleNamespace(event=event("scoped", 1), ack=Mock(), nak=Mock(), attempt=1)
    try:
        assert hub._deliver(reactor, delivery) == "handled"
        provision.assert_called_once_with(own)
        handler.assert_called_once_with(delivery.event)
        delivery.ack.assert_called_once_with()
    finally:
        hub.stop()
        bus.close()


@pytest.mark.feature("hub-shared-ledger-copy")
def test_one_hub_process_hands_one_ledger_copy_to_admission_readiness_and_preemption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = memory.open_bus(BusConfig())
    served: list[Any] = []
    built: list[registry.Registry] = []
    configured = registry.configured

    def serve(bus: Any, admitter: Any = None, free: Any = None) -> None:
        served.append(admitter)

    def configure(bus: Any, **wiring: Any) -> registry.Registry:
        built.append(configured(bus, **wiring))
        return built[-1]

    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner.buckets, "provision", lambda bus: None)
    monkeypatch.setattr(runner.exits, "serve", lambda bus: None)
    monkeypatch.setattr(runner.master_grants, "serve", lambda bus: None)
    monkeypatch.setattr(runner.slots, "serve", serve)
    monkeypatch.setattr(registry, "configured", configure)
    monkeypatch.setattr(runner.HubRunner, "run_once", lambda self: {})
    assert runner.main(["run", "--once"]) == 0
    holders = {reactor.name: getattr(reactor.poll, "__self__", None) for reactor in built[0]}
    [admitter] = served
    assert admitter is not None
    assert getattr(holders["readiness"], "_source") is admitter.source
    assert getattr(holders["preemption"], "_source") is admitter.source


class ReadLedger:
    """A ledger that records each claim gate and task rows read and refuses the swarm named refused."""

    def __init__(self, refused: str = "") -> None:
        self.refused = refused
        self.reads: list[tuple[str, str]] = []

    def focus_verdicts(self, slug: str, target: str) -> None:
        self.reads.append(("gate", slug))
        if slug == self.refused:
            raise SystemExit("the ledger refused the credential")

    def tasks_where(self, slug: str, **filters: Any) -> list[dict[str, Any]]:
        self.reads.append(("rows", slug))
        return []


class HeldInterval:
    """An interval that never fires on its own; a test calls its callback."""

    built: list["HeldInterval"] = []

    def __init__(self, callback: Callable[[], None], *, every: float, at_once: bool = False) -> None:
        self.callback, self.every, self.at_once = callback, every, at_once
        self.events: list[str] = []
        HeldInterval.built.append(self)

    def start(self) -> None:
        self.events.append("start")

    def close(self) -> None:
        self.events.append("close")
        if self.every == 30.0:
            raise RuntimeError("scheduled interval did not stop")


def _copied_hub(monkeypatch: pytest.MonkeyPatch, redis: Any, ledger: ReadLedger) -> list[tuple[str, str]]:
    """Run a hub over two events swarms until its first pass ends; the reads its slots responder found done when it
    subscribed."""
    from scripts.hub import admission
    from scripts.swarm import readiness
    from scripts.swarm.store import RedisStore, SwarmConfig

    store = RedisStore(redis)
    for slug in ("one", "two"):
        store.create(SwarmConfig(slug, "/repo", 2, 2))
    before: list[tuple[str, str]] = []
    HeldInterval.built = []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(readiness, "connect", lambda: store)
    monkeypatch.setattr(admission, "connect", lambda: store)
    monkeypatch.setattr(readiness, "LedgerClient", lambda service: ledger)
    monkeypatch.setattr(admission, "LedgerClient", lambda service: ledger)
    monkeypatch.setattr(runner, "Interval", HeldInterval)
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter, free: before.extend(ledger.reads))
    monkeypatch.setattr(runner.exits, "serve", lambda bus: None)
    monkeypatch.setattr(runner.master_grants, "serve", lambda bus: None)
    monkeypatch.setattr(runner.HubRunner, "run_once", stop_after(iter([{"page": ["handled"]}])))
    with pytest.raises(Stop):
        runner.main(["run"])
    return before


@pytest.mark.feature("hub-ledger-copies-before-claims")
def test_a_hub_reads_every_events_ledger_before_it_answers_claims_and_on_every_interval(
    monkeypatch: pytest.MonkeyPatch, hive: Any
) -> None:
    ledger = ReadLedger()
    both = [("gate", "one"), ("rows", "one"), ("gate", "two"), ("rows", "two")]
    assert _copied_hub(monkeypatch, hive, ledger) == both
    [keeper] = [each for each in HeldInterval.built if each.every == 30.0]
    assert keeper.events == ["start", "close"]
    ledger.reads.clear()
    keeper.callback()
    assert ledger.reads == both


@pytest.mark.feature("ledger-read-waits-for-no-copy-save")
def test_a_running_hub_saves_its_ledger_copy_every_200_changes_and_leaves_the_default_behind(
    monkeypatch: pytest.MonkeyPatch, hive: Any
) -> None:
    from scripts.swarm_ledger.repository import host_entries, sqlite

    running: list[int] = []

    def run(hub: runner.HubRunner, once: bool) -> int:
        running.append(host_entries.behind)
        raise Stop

    monkeypatch.setattr(runner, "_run", run)
    before = host_entries.behind
    _copied_hub(monkeypatch, hive, ReadLedger())
    assert running == [200]
    assert running[0] < sqlite.CHANGES_KEPT
    assert host_entries.behind == before


@pytest.mark.feature("root-slots-counted-before-the-claim")
def test_a_hub_counts_the_waiting_root_tasks_of_every_swarm_on_an_interval_it_ends(
    monkeypatch: pytest.MonkeyPatch, hive: Any
) -> None:
    ledger = ReadLedger()
    _copied_hub(monkeypatch, hive, ledger)
    [counter] = [each for each in HeldInterval.built if each.every == 40.0]
    assert counter.at_once
    assert counter.events == ["start", "close"]
    ledger.reads.clear()
    counter.callback()
    assert ledger.reads == [("rows", "one"), ("rows", "two")]


@pytest.mark.feature("hub-ledger-copies-before-claims")
def test_a_refused_ledger_read_leaves_a_line_and_the_hub_reads_the_next_swarm_and_serves(
    monkeypatch: pytest.MonkeyPatch, hive: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = ReadLedger(refused="one")
    assert _copied_hub(monkeypatch, hive, ledger) == [("gate", "one"), ("gate", "two"), ("rows", "two")]
    assert "hub: ledger copy swarm=one not read: SystemExit: the ledger refused" in capsys.readouterr().err


@pytest.mark.feature("hub-ledger-copies-before-claims")
def test_a_hub_reads_the_notes_and_ended_agents_of_every_swarm_before_it_answers_claims_and_on_every_interval(
    monkeypatch: pytest.MonkeyPatch, hive: Any
) -> None:
    from scripts.inbox.seats import SeatMemory
    from scripts.swarm.store import RedisStore

    ledger = ReadLedger()
    monkeypatch.setattr(SeatMemory, "scoped", lambda memory, slug, seat: ledger.reads.append(("notes", slug)))
    monkeypatch.setattr(RedisStore, "earlier_lives", lambda store, slug, task: ledger.reads.append(("ended", slug)))
    lists = {(kind, slug) for kind in ("notes", "ended") for slug in ("one", "two")}
    assert lists <= set(_copied_hub(monkeypatch, hive, ledger))
    [keeper] = [each for each in HeldInterval.built if each.every == 30.0]
    ledger.reads.clear()
    keeper.callback()
    assert lists <= set(ledger.reads)


@pytest.mark.feature("claim-waits-side-by-side")
def test_a_hub_checks_the_account_seats_of_a_claim_over_its_own_open_connection(
    monkeypatch: pytest.MonkeyPatch, hive: Any
) -> None:
    from scripts.events import factory
    from scripts.hive import registry as hives
    from scripts.hub.admission import Admission

    built: list[Admission] = []

    def kept(**given: Any) -> Admission:
        built.append(Admission(**given))
        return built[-1]

    def another(config: BusConfig) -> Bus:
        raise AssertionError("the claim opened a connection of its own")

    own = memory.open_bus(BusConfig())
    monkeypatch.setattr(own, "close", lambda: None)
    monkeypatch.setattr(runner, "open_bus", lambda config: own)
    monkeypatch.setattr(runner, "Admission", kept)
    monkeypatch.setattr(factory, "open_bus", another)
    _copied_hub(monkeypatch, hive, ReadLedger())
    slots = [{"harness": "claude", "account": "a", "cap": 1}]
    hives.beat(hive, "hive-a", {"heartbeat_at": 6_000, "slots": slots})

    assert built[0]._seatless("one", {"hive": "hive-a", "lane": "eng"}, {"id": "t1", "lane": "eng"}) == ""


class StoredLedger:
    """The stored ledger read in this process through the ledger API routes, as the hub's own client reads it."""

    def focus_verdicts(self, slug: str, target: str) -> None:
        with pytest.raises(urllib.error.HTTPError, match="404"):
            database_ledger.request(slug, f"focus/{target}")

    def tasks_where(self, slug: str, **filters: Any) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(ledger_client.where_query(**filters))
        rows: list[dict[str, Any]] = database_ledger.request(slug, f"tasks?{query}")["data"]
        return rows


@pytest.mark.feature("hub-ledger-copies-before-claims")
def test_reads_after_the_hub_copied_a_ledger_load_none_of_it_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    slug = f"copied-{uuid.uuid4().hex[:8]}"
    storage.default().create(slug, {"title": "Copied", "overview": "o", "phases": [{"title": "One"}]})
    storage.default().forget()
    whole: list[str] = []
    for name in ("load", "fetched"):
        real = getattr(sqlite, name)
        monkeypatch.setattr(sqlite, name, lambda *args, name=name, real=real: whole.append(name) or real(*args))
    view = admission_view.Narrow(cast(Any, None), StoredLedger())
    view.copy(slug)
    assert whole == ["load"]
    view.copy(slug)
    assert whole == ["load"]
