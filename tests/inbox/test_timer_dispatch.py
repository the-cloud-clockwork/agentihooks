import multiprocessing
import signal
from collections.abc import Callable
from dataclasses import replace
from multiprocessing.connection import Connection
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hub.inbox_wake import InboxWake
from scripts.hub.registry import Registry
from scripts.hub.runner import HubRunner
from scripts.hub.timers import Timers
from scripts.inbox.bus import Message, SeatInbox
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore
from tests.events.nats_server import running
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = pytest.mark.unit


def _config(url: str) -> BusConfig:
    return BusConfig(backend="nats", url=url, queue=QueuePolicy(ack_wait_ms=50))


def _parts(bus: Any, clock: Callable[[], int]) -> tuple[InboxStore, InboxWake, Timers]:
    records = Answering(bus, "dispatch-proof")
    client: Any = StoreClient(lambda: records)
    worker = AgentRecord("worker", "eng", "task", pane_id="p1", harness="codex")
    master = AgentRecord("boss", "master", "master", seat="master@sw")
    store = SimpleNamespace(redis=client, agents=lambda slug: [worker, master], key=RedisStore(client).key)
    reactor = InboxWake(bus, store=store, herdr=FakeHerdr({"p1": "idle"}), ledger=FakeLedger(), clock=clock, environ={})
    return InboxStore(client), reactor, Timers(bus, clock)


def _crash_after_callback(url: str, now: int, ready: Connection) -> None:
    bus = open_bus(_config(url))
    _, reactor, timers = _parts(bus, lambda: now)

    def effect_then_exit(event: Envelope) -> None:
        reactor.handle(event)
        print(f"callback completed before acknowledgement: {event.id}", flush=True)
        ready.send(event.id)
        ready.recv()
        raise AssertionError("the parent did not kill the runner")

    hub = HubRunner(
        bus,
        Registry([reactor.reactor(), replace(reactor.expiry_reactor(), handler=effect_then_exit), timers.reactor()]),
        "before-crash",
        clock=lambda: now,
        lease_ttl_ms=1,
        detach=False,
    )
    for _ in range(20):
        hub.run_once(timeout_ms=100)
    raise AssertionError("the due callback did not run")


@pytest.mark.feature("inbox-wake-process-restart")
def test_process_death_after_callback_preserves_one_wake_and_the_next_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    with running(tmp_path / "nats") as url:
        bus = open_bus(_config(url))
        try:
            records = Answering(bus, "dispatch-proof")
            records.provision()
            records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
            inbox, _, _ = _parts(bus, lambda: 0)
            item = inbox.send("sender", "worker", "restart must keep the wake ladder")
            event = SeatInbox(bus, "sw").send("worker", Message(item.id, item.sender, item.text))
        finally:
            bus.close()
        context = multiprocessing.get_context("spawn")
        ready, child_pipe = context.Pipe()
        child = context.Process(target=_crash_after_callback, args=(url, event.time, child_pipe))
        child.start()
        child_pipe.close()
        try:
            assert ready.poll(30), "the runner did not complete its callback"
            assert ready.recv()
        finally:
            child.kill()
            child.join(10)
            ready.close()
        assert child.exitcode == -signal.SIGKILL
        bus = open_bus(_config(url))
        clock = SimpleNamespace(now=event.time + 2)
        hub = None
        try:
            inbox, reactor, timers = _parts(bus, lambda: clock.now)
            assert [row.get("event") for row in inbox.history(item.id)].count("woken") == 1
            request = reactor.state.get(reactor._key("sw", item.id))
            assert request is not None
            next_request = Envelope.decode(request.value)
            assert next_request.type == "deadline.scheduled"
            assert next_request.version == 2
            hub = HubRunner(
                bus,
                Registry([reactor.reactor(), reactor.expiry_reactor(), timers.reactor()]),
                "after-crash",
                clock=lambda: clock.now,
                lease_ttl_ms=1,
                detach=False,
            )
            for _ in range(8):
                hub.run_once(timeout_ms=100)
            assert [row.get("event") for row in inbox.history(item.id)].count("woken") == 1
            clock.now = next_request.data["deadline_ms"]
            for _ in range(8):
                hub.run_once(timeout_ms=100)
            assert [row.get("event") for row in inbox.history(item.id)].count("woken") == 2
            print("runner restarted: replay kept one wake; next deadline advanced the same item once")
        finally:
            if hub is not None:
                hub.stop()
            bus.close()
