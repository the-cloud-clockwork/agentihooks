"""The exits sweep reads the mail of every busy seat together in each inbox world."""

import json
from typing import Any

import pytest

from scripts.feature_checks import exits_batched
from scripts.hive import auth, scope
from scripts.inbox import exits
from scripts.inbox import store as inbox_store
from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.swarm.execution import ExecutionRegistry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
WORLDS = ("", "m1", "m2", "m3")
SEAT = "eng-1@sw"
Fleet = tuple[Any, RedisStore, InboxStore]


def fleet_of(masters: int = 1) -> Fleet:
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    for member in filter(None, WORLDS):
        redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
        redis.sadd(auth.INDEX, member)
    set_masters(redis, masters)
    return redis, store, InboxStore(redis)


def set_masters(redis: Any, count: int) -> None:
    from scripts.swarm_v2.masters import MasterSeats

    redis.hset(MasterSeats(redis).key("sw"), "count", count)


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    monkeypatch.setattr(scope, "member", lambda: "")
    return fleet_of()


def seated(store: RedisStore, seat: str, lane: str = "eng", hive: str = "", task: str = "now") -> str:
    name: str = store.next_name("sw", lane)
    store.start_execution("sw", AgentRecord(name, lane, task, seat=seat, hive=hive), "")
    store.seats.occupy(seat, name, 1)
    return name


def busy_live_seat(redis: Any, store: RedisStore, number: int) -> list[tuple[InboxStore, str]]:
    """A live agent whose seat holds mail it took, mail it took for an earlier task and a notice meant for it."""
    seat, world = f"eng-{number + 1}@sw", WORLDS[number % len(WORLDS)]
    name, home = seated(store, seat, hive=world), InboxStore(redis, world=world)
    taken = [home.send("sender", seat, "contract", task=task).id for task in ("now", "earlier")]
    for item in taken:
        home.deliver(item, name)
    notice = home.send(exits.BY, seat, "push and hand off", ref="sw:overrun:now").id
    return [(home, item) for item in (*taken, notice)]


def requests_of_a_sweep(live: int, waiting: int) -> int:
    """The store requests of a sweep over that many busy live seats and empty slave seats whose mail waits."""
    redis, store, inbox = fleet_of(masters=waiting)
    slaves = [f"slave{f'-{n}' if n > 1 else ''}@sw" for n in range(1, waiting + 1)]
    for seat in slaves:
        seated(store, seat, "slave")
        store.drop_agent("sw", store.seats.occupant(seat).occupant)
    for _ in range(2):
        assert exits.sweep(inbox, "sw", store, dict) == []
    held = [entry for number in range(live) for entry in busy_live_seat(redis, store, number)]
    keeper = InboxStore(redis, keep_seat=True)
    held += [(inbox, keeper.send("sender", seat, "for the next slave").id) for seat in slaves]
    exits.sweep(inbox, "sw", store, dict)
    states = [home.get(item).state for home, item in held]
    assert set(states) == {"pending", "delivered"}
    before = redis.server.requests
    assert exits.sweep(inbox, "sw", store, dict) == []
    asked: int = redis.server.requests - before
    assert [home.get(item).state for home, item in held] == states
    return asked


@pytest.mark.feature("exits-sweep-busy-seats")
def test_a_sweep_over_seventeen_busy_seats_asks_the_store_as_often_as_over_one_in_each_world(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scope, "member", lambda: "")
    few, live, waiting = (requests_of_a_sweep(*seats) for seats in ((4, 4), (17, 4), (4, 12)))
    assert {"live": live, "waiting": waiting} == {"live": few, "waiting": few}


def mail_of_gone_masters(redis: Any, store: RedisStore, inbox: InboxStore, seats: list[str]) -> list[str]:
    items: list[str] = []
    for seat in seats:
        name = store.next_name("sw", "master")
        store.seats.occupy(seat, name, 1)
        item = inbox.send("sender", seat, "contract").id
        inbox.deliver(item, name)
        store.seats.record_exit(name, seat, "stopped")
        items.append(item)
    return items


@pytest.mark.feature("exits-sweep-busy-seats")
def test_the_gone_takers_of_the_mail_of_many_seats_are_read_together(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope, "member", lambda: "")
    asked: list[int] = []
    for count in (1, 9):
        redis, store, inbox = fleet_of()
        seats = [f"eng-{n + 1}@sw" for n in range(count)]
        items = mail_of_gone_masters(redis, store, inbox, seats)
        mail = inbox.open_items_of(seats)
        before = redis.server.requests
        exits._settle_seat_notices(inbox, mail, set())
        asked.append(redis.server.requests - before)
        assert {inbox.get(item).state for item in items} == {"delivered"}
    assert asked[0] == asked[1]


@pytest.mark.feature("exits-sweep-busy-seats")
def test_a_message_one_step_withdrew_is_told_to_its_sender_once(fleet: Fleet) -> None:
    _, store, inbox = fleet
    gone = store.next_name("sw", "eng")
    store.seats.occupy(SEAT, gone, 1)
    item = inbox.send("sender", SEAT, "contract", task="earlier").id
    inbox.deliver(item, gone)
    store.seats.record_exit(gone, SEAT, "stopped")
    live = seated(store, SEAT)
    exits._settle_world_seats(inbox, "sw", store, {SEAT}, store.agents("sw"), {live})
    assert [entry["state"] for entry in inbox.history(item)] == ["pending", "delivered", "cancelled"]
    assert len(inbox.pending_items("sender")) == 1


@pytest.mark.feature("exits-sweep-busy-seats")
@pytest.mark.parametrize(("moved", "state"), [(True, "pending"), (False, "done")])
def test_a_notice_that_moved_to_another_seat_after_the_mail_was_read_stays_open(
    fleet: Fleet, moved: bool, state: str
) -> None:
    _, store, inbox = fleet
    store.seats.occupy(SEAT, store.next_name("sw", "eng"), 1)
    item = inbox.send(exits.BY, SEAT, "push and hand off", ref="sw:overrun:now").id
    mail = inbox.open_items_of([SEAT])
    if moved:
        inbox.redirect(item, exits.BY, "eng-2@sw", "moved meanwhile")
    exits._settle_seat_notices(inbox, mail, set())
    assert inbox.get(item).state == state


@pytest.mark.feature("exits-sweep-busy-seats")
def test_mail_for_a_task_the_agent_picked_up_as_the_seats_were_read_stays_open(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, inbox = fleet
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t1", seat=SEAT))
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    old = inbox.send("sender", SEAT, "about t1", task="t1").id
    read, sent = InboxStore.open_items_of, list[str]()

    def meanwhile(self: InboxStore, addresses: list[str]) -> dict[str, list[inbox_store.Item]]:
        if not sent:
            store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t2", seat=SEAT))
            sent.append(inbox.send("sender", SEAT, "about t2", task="t2").id)
        return read(self, addresses)

    monkeypatch.setattr(InboxStore, "open_items_of", meanwhile)
    exits._settle_world_seats(inbox, "sw", store, {SEAT}, store.agents("sw"), {"sw-eng-1"})
    assert [inbox.get(item).state for item in (old, *sent)] == ["cancelled", "pending"]


@pytest.mark.feature("exits-sweep-busy-seats")
def test_the_histories_of_many_messages_are_read_in_pages(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    redis, _, inbox = fleet
    items = [inbox.send("sender", SEAT, f"{n}").id for n in range(5)]
    monkeypatch.setattr(inbox_store, "ROW_BATCH", 2)
    before = redis.server.requests
    found = inbox.histories(items)
    assert redis.server.requests - before == 3
    assert found == {item: inbox.history(item) for item in items}
    assert inbox.histories([]) == {}


@pytest.mark.feature("exits-sweep-busy-seats")
def test_the_histories_of_many_seats_are_those_of_each_in_one_request(fleet: Fleet) -> None:
    redis, store, _ = fleet
    seats = [SEAT, "eng-2@sw", "eng-3@sw"]
    for at, seat in enumerate((SEAT, "eng-2@sw", SEAT)):
        store.seats.occupy(seat, store.next_name("sw", "eng"), at)
    before = redis.server.requests
    found = store.seats.histories(seats)
    assert redis.server.requests - before == 1
    assert found == {seat: store.seats.history(seat) for seat in seats}
    assert [len(found[seat]) for seat in seats] == [2, 1, 0]
    assert store.seats.histories([]) == {}


@pytest.mark.feature("exits-sweep-busy-seats")
def test_the_entries_of_many_names_are_those_of_each(fleet: Fleet) -> None:
    _, store, _ = fleet
    names = [store.next_name("sw", lane) for lane in ("eng", "master")]
    store.names.alias("old-worker", names[0])
    asked = [*names, "old-worker", "nobody"]
    found = store.names.entries(asked)
    assert found == {name: store.names.entry(name) for name in asked}
    assert [found[name].get("name") for name in asked] == [*names, names[0], None]
    assert store.names.entries([]) == {}


@pytest.mark.feature("exits-sweep-busy-seats")
def test_the_current_tasks_of_many_agents_are_those_of_each_at_its_seat_in_one_request(fleet: Fleet) -> None:
    redis, store, _ = fleet
    rows = {"working": {}, "over": {"state": "finished"}, "moved": {"seat": "eng-2@sw"}}
    for name, changes in rows.items():
        row = {"name": name, "lane": "eng", "task": "t1", "seat": SEAT, **changes}
        redis.hset(store.key("sw", "agents"), name, json.dumps(row))
    registry, asked = store.execution_registry, dict.fromkeys((*rows, "absent"), SEAT)
    before = redis.server.requests
    found = registry.current_tasks("sw", asked)
    assert redis.server.requests - before == 1
    assert found == {"working": "t1", "over": None, "moved": None, "absent": None}
    assert found == {name: registry.current_task("sw", name, seat) for name, seat in asked.items()}
    assert registry.current_tasks("sw", {}) == {}


@pytest.mark.feature("exits-sweep-busy-seats")
@pytest.mark.parametrize(
    ("owner", "name"),
    [
        (InboxStore, "open_items_of"),
        (InboxStore, "histories"),
        (SeatRegistry, "histories"),
        (ExecutionRegistry, "current_tasks"),
    ],
)
def test_the_registered_check_fails_once_a_read_goes_seat_by_seat(
    monkeypatch: pytest.MonkeyPatch, owner: type, name: str
) -> None:
    from scripts.swarm import fresh_proof

    check, together = exits_batched.batched_reads, getattr(owner, name)
    assert fresh_proof.CHECKS["exits-batched-reads"] is check
    assert check()

    def alone(self: object, *asked: Any) -> dict[str, Any]:
        """Each of the last argument's keys in a read of its own."""
        *before, keys = asked
        ones = [{key: keys[key]} if isinstance(keys, dict) else [key] for key in keys]
        return {key: found for one in ones for key, found in together(self, *before, one).items()}

    monkeypatch.setattr(owner, name, alone)
    assert not check()
