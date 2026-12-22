"""A tick pass reads the handoff transfers and the seated names through their indexes, never whole."""

import json
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm import cli, commands, status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_wake import FakeHerdr
from tests.swarm.test_tick import FakeLedger, FakeRuntime

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("tick_github"),
]
DAY_MS = 86_400_000


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig("sw", ".", 0, 0, state="paused"))
    return saved


def handed(store: RedisStore, name: str, task: str, at: int, seat: str = "eng-1@sw") -> dict[str, Any]:
    return transfers.record(store, "sw", AgentRecord(name, "eng", task, seat=seat), "recycle", f"# {task} {at}", at)


def whole_reads(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    redis: Any = store.redis
    hgetall, mget = redis.hgetall, redis.mget

    def counted(key: str) -> dict[str, str]:
        if key == store.key("sw", "transfers"):
            reads.append("transfers")
        return hgetall(key)

    def pointers(keys: Any, *more: Any) -> list[str | None]:
        if any("seat-of:sw-eng-0" in key for key in keys):
            reads.append("seated names")
        return mget(keys, *more)

    monkeypatch.setattr(redis, "hgetall", counted)
    monkeypatch.setattr(redis, "mget", pointers)
    return reads


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_pass_reads_neither_the_transfers_nor_the_seated_names_whole(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = cli.now_ms()
    for number in range(3):
        store.seats.occupy(f"eng-{number + 1}@sw", f"sw-eng-{number}", now)
        handed(store, f"sw-eng-{number}", f"t{number}", now - number)

    def run() -> None:
        cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({}))

    run()
    run()
    reads = whole_reads(store, monkeypatch)
    run()
    assert reads == []
    assert [row["task"] for row in commands.view(store, "sw")["transfers"]] == ["t2", "t1", "t0"]
    transfers.list_transfers(store, "sw")
    store.seats.agent_seats("sw")
    assert reads == ["transfers", "seated names"]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_the_published_status_holds_the_newest_transfers_and_every_seats_last(store: RedisStore) -> None:
    for number in range(5):
        handed(store, f"sw-eng-{number}", f"t{number}", number + 1, seat=f"eng-{number % 2 + 1}@sw")
    whole = status.status_report(store, "sw", {"tasks": []})
    shown = status.status_report(store, "sw", {"tasks": []}, handed=2)
    assert len(whole["transfers"]) == 5
    assert shown["transfers"] == whole["transfers"][-2:]
    assert shown["handoffs"] == whole["handoffs"]
    assert [(row["seat"], row["at"]) for row in shown["handoffs"]] == [("eng-1@sw", 5), ("eng-2@sw", 4)]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_transfer_that_moves_to_another_seat_leaves_the_seat_its_earlier_one(store: RedisStore) -> None:
    earlier = handed(store, "sw-eng-1", "t1", 1)
    moved = handed(store, "sw-eng-2", "t2", 2)
    taker = AgentRecord("sw-eng-3", "eng", "t2", seat="eng-2@sw")
    store.seats.occupy(taker.seat, taker.name, 3)
    attached = transfers.attach(store, "sw", taker)
    assert attached is not None and attached["id"] == moved["id"]
    assert [row["id"] for row in transfers.latest_by_seat(store, "sw")] == [earlier["id"], moved["id"]]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_rows_an_older_release_wrote_are_found_by_every_index(store: RedisStore) -> None:
    kept = handed(store, "sw-eng-1", "t1", DAY_MS)
    row = {**kept, "id": "older", "at": DAY_MS + 5, "task": "t9", "seat": "eng-9@sw", "handoff": "# nine"}
    store.redis.hset(store.key("sw", "transfers"), "older", json.dumps(row))
    assert transfers.last_handoff(store, "sw", "t9") == "# nine"
    assert transfers.latest_for_seat(store, "sw", "t9", "eng-9@sw") == row
    assert transfers.latest_for_seat(store, "sw", "t9", "eng-1@sw") is None
    assert transfers.recent(store, "sw", 1) == [row]
    assert transfers.since(store, "sw", DAY_MS + 1) == [row]
    assert transfers.since(store, "sw", DAY_MS) == [kept, row]
    assert transfers.latest_by_seat(store, "sw") == [kept, row]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_attach_takes_the_newest_free_transfer_of_the_task_beyond_one_page(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "PAGE", 2)
    rows = [handed(store, "sw-eng-1", "t1", at) for at in range(1, 6)]
    taken: list[str] = []
    for number in range(5):
        found = transfers.attach(store, "sw", AgentRecord(f"sw-eng-{number + 2}", "eng", "t1", seat="eng-1@sw"))
        assert found is not None
        taken.append(found["id"])
    assert taken == [row["id"] for row in reversed(rows)]
    assert transfers.attach(store, "sw", AgentRecord("sw-eng-9", "eng", "t1", seat="eng-1@sw")) is None


@pytest.mark.feature("tick-pass-reads-by-index")
def test_observe_drops_a_transfer_once_its_seat_and_its_successor_moved_on(store: RedisStore) -> None:
    seat = "eng-1@sw"
    row = handed(store, "sw-eng-1", "t1", 1)
    taker = AgentRecord("sw-eng-2", "eng", "t1", seat=seat, state="working")
    store.put_agent("sw", taker)
    store.seats.occupy(seat, taker.name, 2)
    transfers.attach(store, "sw", taker)
    store.seats.occupy(seat, "sw-eng-3", 3)
    unbound = store.key("sw", "unbound", "transfers")
    transfers.observe(store, "sw", set())
    assert store.redis.smembers(unbound) == {row["id"]}
    store.drop_agent("sw", taker.name)
    transfers.observe(store, "sw", set())
    assert store.redis.smembers(unbound) == set()
    assert transfers.get(store, "sw", row["id"])["binding"] == {"state": "pending"}


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_later_sweep_lists_only_the_names_still_unsettled(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = InboxStore(store.redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
    assert store.seats.unsettled_seats("sw") == []
    monkeypatch.setattr(store.seats, "agent_seats", lambda slug: pytest.fail("every seated name"))
    monkeypatch.setattr(InboxStore, "settled_exits", lambda self: pytest.fail("every settled name"))
    store.seats.occupy("eng-2@sw", "sw-eng-2", 2)
    left = inbox.send("sender", "sw-eng-2", "contract")
    late = inbox.send("sender", "sw-eng-1", "late contract")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(left.id).address, inbox.get(late.id).address) == ("eng-2@sw", "eng-1@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.unsettled_seats("sw") == []
    assert inbox.reopened_exits() == set()


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_sweep_takes_only_its_own_swarms_reopened_names(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    code = store.names.mint_code("sw", "sw", ".")
    own, foreign = f"engineer@{code}-0001", "engineer@ffffff-0001"
    for address in (own, foreign, "sw-eng-1", "other-eng-1", "eng-1@sw", "sender"):
        inbox.send("operator-desk", address, "note")
    assert inbox.reopened_exits() == {own, foreign, "sw-eng-1", "other-eng-1"}
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.reopened_exits() == {foreign, "other-eng-1"}


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_live_agent_an_older_release_seated_is_swept_once_it_is_gone(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    exits.sweep(inbox, "sw", store, dict)
    agent = AgentRecord("sw-eng-1", "eng", "t1", seat="eng-1@sw", state="working")
    store.put_agent("sw", agent)
    store.seats.occupy(agent.seat, agent.name, 1)
    store.seats.close_exits("sw", {agent.name})
    exits.sweep(inbox, "sw", store, dict)
    store.drop_agent("sw", agent.name)
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.exit_of(agent.name)["reason"] == "exited"


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_restore_builds_the_transfer_indexes_the_snapshot_left_out(store: RedisStore) -> None:
    row = handed(store, "sw-eng-1", "t1", 1)
    state = store.export("sw")
    assert [key for key in state["keys"] if key.endswith(":transfers")] == [store.key("sw", "transfers")]
    store.redis.flushall()
    store.restore("sw", json.loads(json.dumps(state)))
    assert transfers.latest_for_seat(store, "sw", "t1", "eng-1@sw") == row
    assert store.seats.unsettled_seats("sw") is None
