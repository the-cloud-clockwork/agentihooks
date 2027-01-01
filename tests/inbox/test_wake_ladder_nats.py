"""The wake ladder of one seat message, from its first wake to the operator, on a real message server."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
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
from tests.inbox.test_records_restart_nats import Server
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = pytest.mark.xdist_group("nats-inbox")
W = 300_000
SEAT, MASTER_SEAT = "eng-1@sw", "master@sw"
OPERATOR = "nobody@operator.invalid"
ROUNDS, QUIET_ROUNDS = 60, 4


class PostedLedger(FakeLedger):
    """A ledger page whose alerts go to an operator address that belongs to nobody."""

    def __init__(self) -> None:
        super().__init__()
        self.posted: list[tuple[str, str | None]] = []

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        super().raise_alert(slug, source, text, item)
        self.posted.append((OPERATOR, item))


class Ladder:
    """One hub with the production wake reactors and timers, on a clock the test moves."""

    def __init__(self, bus: Any, world: SimpleNamespace, holder: str) -> None:
        self.bus, self.world = bus, world
        self.records = Answering(bus, "wake-ladder")
        client: Any = StoreClient(lambda: self.records)
        store = SimpleNamespace(redis=client, agents=lambda slug: [*world.agents], key=RedisStore(client).key)
        self.inbox = InboxStore(client)
        self.reactor = InboxWake(
            bus,
            store=store,
            herdr=world.herdr,
            ledger=world.ledger,
            clock=lambda: world.now,
            environ={"AGENTIHOOKS_INBOX_RETRY_WINDOW_S": "240"},
        )
        timers = Timers(bus, lambda: world.now)
        reactors = Registry([self.reactor.reactor(), self.reactor.expiry_reactor(), timers.reactor()])
        self.hub = HubRunner(bus, reactors, holder, clock=lambda: world.now, detach=False)

    def steps(self, item: str) -> list[str]:
        return [row["event"] for row in self.inbox.history(item) if "event" in row]

    def due(self, item: str) -> int | None:
        entry = self.reactor.state.get(self.reactor._key("sw", item))
        request = Envelope.decode(entry.value) if entry is not None else None
        return request.data["deadline_ms"] if request and request.type == "deadline.scheduled" else None

    def at(self, now: int, item: str, steps: list[str], due: int | None) -> None:
        """Move the clock to now and serve the hub until item stands at steps with its next timer at due, then a few
        rounds more, in which neither moves."""
        self.world.now = now
        for _ in range(ROUNDS):
            self.hub.run_once(timeout_ms=100)
            if (self.steps(item), self.due(item)) == (steps, due):
                break
        for _ in range(QUIET_ROUNDS):
            self.hub.run_once(timeout_ms=100)
        assert (self.steps(item), self.due(item)) == (steps, due)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    found = Server(tmp_path / "nats")
    yield found
    found.kill()


@contextmanager
def opened(server: Server) -> Iterator[Any]:
    url = f"nats://127.0.0.1:{server.port}"
    bus = open_bus(BusConfig(backend="nats", url=url, queue=QueuePolicy(ack_wait_ms=2000)))
    try:
        yield bus
    finally:
        bus.close()


@contextmanager
def serving(server: Server, world: SimpleNamespace, holder: str) -> Iterator[Ladder]:
    with opened(server) as bus:
        ladder = Ladder(bus, world, holder)
        try:
            yield ladder
        finally:
            ladder.hub.stop()


def _agent(name: str, pane: str) -> AgentRecord:
    return AgentRecord(name, "eng", "task", pane_id=pane, harness="codex")


@pytest.mark.feature("inbox-wake-ladder-real-server")
def test_the_whole_ladder_keeps_its_windows_over_a_successor_and_a_server_restart(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    master = AgentRecord("boss", "master", "master", seat=MASTER_SEAT)
    world = SimpleNamespace(
        now=0,
        agents=[_agent("first", "p1"), master],
        herdr=FakeHerdr({"p1": "idle", "p2": "idle"}),
        ledger=PostedLedger(),
    )

    with serving(server, world, "before-restart") as ladder, opened(server) as rival_bus:
        ladder.records.provision()
        ladder.records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        inbox = ladder.inbox
        inbox.seats.occupy(MASTER_SEAT, "boss", at=1)
        inbox.seats.occupy(SEAT, "first", at=1)
        item = inbox.send("sender", SEAT, "climb the whole ladder").id
        mail = SeatInbox(ladder.bus, "sw")
        start = mail.send(SEAT, Message(item, "sender", "climb the whole ladder")).time
        ladder.at(start, item, ["woken"], start + W)
        assert [pane for pane, _ in world.herdr.prompts] == ["p1"]

        readers = [mail.consumer(SEAT, "one"), SeatInbox(rival_bus, "sw").consumer(SEAT, "two")]
        with ThreadPoolExecutor(2) as pool:
            fetched = list(pool.map(lambda reader: reader.fetch(1, 500), readers))
        assert sorted(map(len, fetched)) == [0, 1]
        won = fetched.index(max(fetched, key=len))
        [stale] = fetched[won]
        assert stale.event.id == item
        assert not readers[1 - won].confirm(stale)

        bound = start + W // 2
        inbox.seats.occupy(SEAT, "successor", at=bound)
        world.agents[0] = _agent("successor", "p2")
        [fresh] = mail.consumer(SEAT, "successor").fetch(1, 10_000)
        assert fresh.event == stale.event
        assert not readers[won].confirm(stale)
        assert inbox.get(item).state == "pending"

    server.kill()
    server.start()

    with serving(server, world, "after-restart") as ladder:
        assert (ladder.steps(item), ladder.due(item)) == (["woken"], start + W)
        ladder.at(start + W, item, ["woken"], bound + W)
        ladder.at(bound + W - 1, item, ["woken"], bound + W)
        ladder.at(bound + W, item, ["woken"] * 2, bound + 2 * W)
        ladder.at(bound + 2 * W, item, ["woken"] * 3, bound + 3 * W)
        assert [pane for pane, _ in world.herdr.prompts] == ["p1", "p2", "p2"]
        ladder.at(bound + 3 * W - 1, item, ["woken"] * 3, bound + 3 * W)
        assert ladder.inbox.inbox(MASTER_SEAT) == []

        raised = ["woken"] * 3 + ["escalated_master"]
        ladder.at(bound + 3 * W, item, raised, bound + 4 * W)
        ladder.at(bound + 4 * W - 1, item, raised, bound + 4 * W)
        [notice] = ladder.inbox.inbox(MASTER_SEAT)
        assert world.ledger.posted == []

        ended = [*raised, "escalated_operator"]
        ladder.at(bound + 4 * W, item, ended, None)
        ladder.at(bound + 7 * W, item, ended, None)
        assert world.ledger.posted == [(OPERATOR, item)]
        assert [row.id for row in ladder.inbox.inbox(MASTER_SEAT)] == [notice.id]
        assert len(world.herdr.prompts) == 3
