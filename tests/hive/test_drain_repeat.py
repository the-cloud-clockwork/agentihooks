"""A drain orders a worker that wrote no handoff in five minutes once more and names it to the slave seat."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.hive import handoff_order, master_notice, remove, scope
from scripts.inbox import relay
from scripts.inbox.store import InboxStore, Item
from scripts.storage.errors import StoreSilent
from scripts.swarm.store import AgentRecord
from tests.hive.test_remove import SLUG, Clock, Run, Swarm, _host, _member  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.unit

WORKER = "engineer@abcdef-0001"
SLAVE_SEAT = f"slave@{SLUG}"
MASTER_SEAT = f"master@{SLUG}"
LAST_BEFORE = 300 - remove.POLL_S


class Watched(Clock):
    """A drain's clock that notes the mail of two addresses at each poll and lets every agent go at ``end``."""

    def __init__(self, store: Any, end: float, at: Callable[[float], None] = lambda now: None) -> None:
        super().__init__(store, "", 0)
        self.end, self.at = end, at
        self.orders: dict[float, list[Item]] = {}
        self.notes: dict[float, list[Item]] = {}

    def sleep(self, seconds: float) -> None:
        self.orders[self.now] = _mail(self.store, WORKER)
        self.notes[self.now] = _notes(self.store)
        self.now += seconds
        self.at(self.now)
        if self.now >= self.end:
            for agent in self.store.agents(SLUG):
                self.store.put_agent(SLUG, replace(agent, state="finished"))


def _mail(store: Any, address: str) -> list[Item]:
    return [item for inbox in InboxStore(store.redis).worlds() for item in inbox.inbox(address)]


def _notes(store: Any) -> list[Item]:
    """What the front door pair holds beside the notice that the drain began."""
    held = _mail(store, MASTER_SEAT) + _mail(store, SLAVE_SEAT)
    return [item for item in held if item.sender != master_notice.SENDER]


@pytest.fixture
def store() -> Swarm:
    from tests.store_double import StoreDouble

    return Swarm(StoreDouble())


@pytest.fixture
def member(store: Swarm) -> str:
    return _member(store)


def _working(store: Swarm, member: str, name: str = WORKER, lane: str = "eng") -> None:
    store.put_agent(SLUG, AgentRecord(name, lane, "t1", seat=f"{lane}-1@{SLUG}", hive=member, state="working"))


def _drain(kind: str, store: Swarm, member: str, clock: Clock, folder: Path) -> str:
    host = _host(clock, cast(Any, Run()), folder)
    if kind == "roll":
        return remove.settle(cast(Any, store), member, 3600, host)
    return "\n".join(remove.drain(cast(Any, store), remove.Plan(member, "anton-9", "p", wait_s=3600), host))


@pytest.mark.parametrize(("kind", "text"), [("roll", handoff_order.ROLL), ("remove", handoff_order.ORDER)])
@pytest.mark.feature("drain-order-by-hook")
def test_a_worker_with_no_handoff_after_five_minutes_is_ordered_once_more_and_named_once(
    store: Swarm, member: str, tmp_path: Path, kind: str, text: str
) -> None:
    _working(store, member)
    clock = Watched(store, 1200)

    told = _drain(kind, store, member, clock, tmp_path)

    assert (len(clock.orders[LAST_BEFORE]), clock.notes[LAST_BEFORE]) == (1, [])
    first, again = clock.orders[300]
    assert first.text == again.text == text.format(hive=member, slug=SLUG)
    assert handoff_order.is_order(again)
    [note] = clock.notes[300]
    assert (note.sender, note.fyi) == (WORKER, True)
    assert WORKER in note.text and "t1" in note.text and member in note.text and "5 minutes" in note.text
    assert (len(clock.orders[1200 - remove.POLL_S]), len(clock.notes[1200 - remove.POLL_S])) == (2, 1)
    assert "1 ordered to hand off" in told or "1 agents ordered to hand off" in told
    assert [item.state for item in _mail(store, WORKER)] == ["cancelled", "cancelled"]


@pytest.mark.feature("drain-order-by-hook")
def test_a_worker_that_handed_off_before_five_minutes_is_neither_ordered_again_nor_named(
    store: Swarm, member: str, tmp_path: Path
) -> None:
    _working(store, member)

    def handed(now: float) -> None:
        if now == LAST_BEFORE:
            store.envelopes[(SLUG, "t1")] = {"agent": WORKER}

    clock = Watched(store, 900, handed)
    _drain("remove", store, member, clock, tmp_path)

    assert len(_mail(store, WORKER)) == 1
    assert _notes(store) == []


@pytest.mark.parametrize("lane", ["master", "slave"])
@pytest.mark.feature("drain-order-by-hook")
def test_a_master_and_a_slave_get_one_order_and_are_not_named(
    store: Swarm, member: str, tmp_path: Path, lane: str
) -> None:
    name = f"{lane}@abcdef-0002"
    _working(store, member, name, lane)
    clock = Watched(store, 900)

    _drain("roll", store, member, clock, tmp_path)

    assert len(_mail(store, name)) == 1
    assert _notes(store) == []


@pytest.mark.feature("drain-order-by-hook")
def test_a_pass_the_store_broke_off_sends_the_second_order_and_the_note_once(
    store: Swarm, member: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _working(store, member)
    plain, broken = InboxStore.send, list[str]()

    def send(self: InboxStore, sender: str, *args: Any, **kwargs: Any) -> Item:
        if sender == WORKER and not broken:
            broken.append(sender)
            raise StoreSilent("no answer")
        return plain(self, sender, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    _drain("roll", store, member, Watched(store, 600), tmp_path)

    assert broken == [WORKER]
    assert len(_mail(store, WORKER)) == 2
    assert len(_notes(store)) == 1


@pytest.mark.feature("drain-order-by-hook")
def test_the_note_of_a_hive_member_reaches_the_swarm_through_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive.drain_repeat import REPEAT_S, Repeats
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.hive import test_member_scope as scoped
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    swarm = RedisStore(redis)
    swarm.create(SwarmConfig("fixture", "agentihooks", 1, 0))
    name = scoped.place(swarm, "m1")
    scoped.join(redis, "m1")
    with monkeypatch.context() as pod:
        scoped.as_member(pod)
        assert scope.member() == "m1"
        inbox, repeats = InboxStore(redis), Repeats()
        text = handoff_order.ROLL.format(hive="m1", slug="fixture")
        ordered = {("fixture", name): inbox.send(handoff_order.SENDER, name, text).id}
        waiting = [("fixture", AgentRecord(name, "eng", "t1", hive="m1", state="working"))]
        for now in (0, REPEAT_S):
            repeats.run(inbox, ordered, waiting, handoff_order.ROLL, "m1", now)
        assert [item.text for item in inbox.inbox(name)] == [text, text]

    with monkeypatch.context() as controller:
        controller.setattr(scope, "member", lambda environ=None: "elsewhere")
        controller.setattr(scope, "joined", lambda client: ["m1"])
        [passed] = relay.relay(redis)
    note = InboxStore(redis).get(passed)
    assert (note.sender, note.address, note.fyi) == (name, "master@fixture", True)
