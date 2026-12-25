"""Who needs a seat's open mail reads no closed item: on 25 December one listing of a seat with 10,205 items, 43 of them
open, took 50 seconds of the message store."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import cli
from scripts.inbox.store import ROW_BATCH, InboxStore, Item, _fields
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SEAT, NAME = "slave@sw", "slave@a1b2c3-0001"
CLOSED, OPEN = 2000, ["open-1", "open-2", "open-3"]
FEW = 500


@pytest.fixture
def crowded(monkeypatch: pytest.MonkeyPatch) -> InboxStore:
    """A seat whose list holds two thousand closed items and three open ones, indexed as a send and a close leave it."""
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy(SEAT, NAME, 1)
    states = [*[(f"closed-{n}", "done") for n in range(CLOSED)], *[(item_id, "confirmed") for item_id in OPEN]]
    with redis.pipeline() as pipe:
        for at, (item_id, state) in enumerate(states, 1):
            item = Item(item_id, "engineer@a1b2c3-0002", SEAT, f"text {item_id}", state, at, at, sequence=at)
            pipe.hset(inbox.key("item", item_id), mapping=_fields(item))
            pipe.zadd(inbox.key("address", SEAT), {item_id: at})
            if state != "done":
                pipe.zadd(inbox.key("open", SEAT), {item_id: at})
            if at % ROW_BATCH == 0:
                pipe.execute()
        pipe.set(inbox.key("open-size", SEAT), len(states))
        pipe.sadd(inbox.key("open-indexed"), SEAT)
        pipe.sadd(inbox.key("indexed"), SEAT)
        pipe.execute()
    monkeypatch.setattr(cli, "connect", lambda: inbox)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    return inbox


@pytest.fixture
def reads(crowded: InboxStore, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The number of records each request to the message store asked for or got, from here on."""
    from scripts.inbox.record_store import Answering

    counted: list[int] = []
    at_once, below = Answering.at_once, Answering.below

    def together(records: Answering, keys: list[str]) -> Any:
        counted.append(len(keys))
        return at_once(records, keys)

    def listed(records: Answering, root: str, beside: str = "", revision: int = 0) -> Any:
        found = below(records, root, beside, revision)
        counted.append(len(found))
        return found

    monkeypatch.setattr(Answering, "at_once", together)
    monkeypatch.setattr(Answering, "below", listed)
    return counted


@pytest.mark.feature("open-mail-reads")
def test_msg_inbox_lists_the_open_items_and_reads_no_closed_one(
    crowded: InboxStore, reads: list[int], capsys: pytest.CaptureFixture[str]
) -> None:
    for argv in (["inbox"], ["inbox", "--of", SEAT]):
        assert cli.main(argv) == 0
        assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == OPEN
    assert sum(reads) < FEW


@pytest.mark.feature("open-mail-reads")
def test_msg_inbox_all_still_lists_the_closed_items_that_are_kept(
    crowded: InboxStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["inbox", "--all", "--page", "5"]) == 0
    assert [line.split("\t")[0] for line in capsys.readouterr().out.splitlines()] == OPEN


def reminder(inbox: InboxStore) -> object:
    return [item.id for item in inbox.unsettled(NAME, 10_000)] == OPEN


def envelope(inbox: InboxStore) -> object:
    from scripts.handoff import envelope as handoff

    held = handoff._open_items(RedisStore(inbox.redis), SimpleNamespace(name=NAME))
    return [row["id"] for row in held] == OPEN


def wait_notices(inbox: InboxStore) -> object:
    from scripts.swarm import waits

    waits.settle_notices(inbox, AgentRecord(NAME, "slave", "t1", seat=SEAT), "progress")
    return True


def push_notices(inbox: InboxStore) -> object:
    from scripts.gates.base import Who
    from scripts.gates.push_stop import PushStop

    who = Who(name=SEAT, swarm="sw", lane="slave", task="t1")
    gate = PushStop()
    gate.settle(RedisStore(inbox.redis), who)
    gate.notify(RedisStore(inbox.redis), who, "text open-1")
    return len(inbox.open_items(SEAT)) == 3


def master_down(inbox: InboxStore) -> object:
    from scripts.swarm.tick import tick
    from scripts.tick.steps import masters

    config, ledger = SimpleNamespace(state="running"), SimpleNamespace()
    runtime = SimpleNamespace(live_names=lambda: set[str]())
    store = RedisStore(inbox.redis)
    seat, tick_seat = SEAT, tick.seat_address
    try:
        tick.seat_address = lambda slug, lane: seat
        return masters._master_down("sw", config, store, ledger, runtime, 10**13) == []
    finally:
        tick.seat_address = tick_seat


def seat_retired(inbox: InboxStore) -> object:
    from scripts.swarm_v2 import master_scale

    master_scale._retire("sw", RedisStore(inbox.redis), SEAT, None, 1)
    return [item.id for item in inbox.open_items("master@sw")] == OPEN


@pytest.mark.feature("open-mail-reads")
@pytest.mark.parametrize("reader", [reminder, envelope, wait_notices, push_notices, master_down, seat_retired])
def test_code_that_needs_the_open_items_reads_no_closed_one(
    crowded: InboxStore, reads: list[int], reader: Callable[[InboxStore], object]
) -> None:
    assert reader(crowded) is True
    assert sum(reads) < FEW
