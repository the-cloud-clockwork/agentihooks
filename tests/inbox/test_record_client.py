"""Commands joined into one step: read together, seen by each other, stored at once or not at all."""

from collections.abc import Callable
from threading import Thread
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.events.record_names import PARTS
from scripts.inbox import record_bell
from scripts.inbox.record_client import ON_RECORDS, StoreClient
from scripts.inbox.record_layout import head_of
from scripts.inbox.record_step import Moved, apart, as_one
from scripts.inbox.records import GATE, Record, Step
from scripts.storage.errors import LoginRefused
from scripts.swarm.keyspace import ROOT
from tests.inbox.test_record_copies import Held

ROW, LIST, OTHER = (f"{ROOT}:swarm:rig:{part}" for part in ("agents", "history", "config"))
LONG = {f"agent-{number}": "working" for number in range(500)}


class Moving(Held):
    """Records in a dict whose commit refuses a step that read what moved. before runs ahead of each commit."""

    def __init__(self) -> None:
        super().__init__()
        self.records[GATE] = Record(ON_RECORDS.encode(), 1)
        self.logins = self
        self.bus = SimpleNamespace(_nc=SimpleNamespace(stats={"reconnects": 0}, is_connected=True))
        self.reads: list[list[str]] = []
        self.commits = 0
        self.before: list[Callable[[], object]] = []

    def many(self, keys: list[str]) -> dict[str, Record]:
        self.reads.append(keys)
        return super().many(keys)

    def verify(self, step: Step, keys: list[str]) -> None:
        if any(self.records.get(key, Record(None, 0)) != step.read[key] for key in keys):
            raise StateConflict("moved")

    def commit(self, step: Step) -> None:
        if self.before:
            self.before.pop(0)()
        self.verify(step, list(step.read))
        self.commits += 1
        super().commit(step)


@pytest.fixture
def held() -> Moving:
    return Moving()


@pytest.fixture
def client(held: Moving) -> StoreClient:
    found = StoreClient(None, lambda: held)
    assert found.on_records()
    held.reads.clear()
    return found


def _agents(client: StoreClient, held: Moving) -> tuple[dict[str, str], int]:
    """The agent list and how many of its rows the records were asked for."""
    held.asked.clear()
    rows = client.hgetall(ROW)
    return rows, sum(name.startswith(f"{PARTS}.") for name in held.asked)


@pytest.mark.feature("record-list-copies")
def test_a_held_hash_is_read_whole_once_after_a_lost_connection(client: StoreClient, held: Moving) -> None:
    client.hset(ROW, mapping=LONG)
    assert _agents(client, held) == (LONG, len(LONG))
    held.bus._nc.stats["reconnects"] += 1
    client.hset(ROW, "agent-7", "done")
    rows = {**LONG, "agent-7": "done"}
    assert _agents(client, held) == (rows, len(LONG))
    assert _agents(client, held) == (rows, 0)
    client.hset(ROW, "agent-8", "done")
    assert _agents(client, held) == (rows | {"agent-8": "done"}, 1)


@pytest.mark.feature("record-list-copies")
def test_a_connection_lost_while_the_changes_are_read_follows_no_copy(
    monkeypatch: pytest.MonkeyPatch, client: StoreClient, held: Moving
) -> None:
    since = held.since

    def restored(root: str, after: int, revision: int) -> dict[str, Record] | None:
        held.bus._nc.stats["reconnects"] += 1
        since(root, after, revision)
        return {}

    client.hset(ROW, mapping=LONG)
    assert _agents(client, held)[0] == LONG
    client.hset(ROW, "agent-7", "done")
    monkeypatch.setattr(held, "since", restored)
    assert _agents(client, held) == (LONG | {"agent-7": "done"}, 1 + len(LONG))


@pytest.mark.feature("record-list-copies")
def test_a_connection_lost_while_the_head_is_read_lends_no_copy(
    monkeypatch: pytest.MonkeyPatch, client: StoreClient, held: Moving
) -> None:
    at_once = held.at_once

    def restored(keys: list[str]) -> tuple[dict[str, Record], bool]:
        held.bus._nc.stats["reconnects"] += 1
        return at_once(keys)

    client.hset(ROW, mapping=LONG)
    assert _agents(client, held)[0] == LONG
    row = next(name for name in held.records if name.startswith(f"{PARTS}.") and name.endswith(".agent-7"))
    held.records[row] = Record(b'{"agent-7": "restored"}', held.records[row].revision)
    monkeypatch.setattr(held, "at_once", restored)
    assert _agents(client, held) == (LONG | {"agent-7": "restored"}, len(LONG))


@pytest.mark.feature("joined-record-step")
def test_joined_commands_and_pipelines_ask_once_see_each_other_and_are_stored_together(
    client: StoreClient, held: Moving
) -> None:
    def body() -> list[Any]:
        client.hset(ROW, "a", "starting")
        with client.pipeline() as pipe:
            pipe.watch(ROW)
            seen = pipe.hget(ROW, "a")
            pipe.multi()
            pipe.rpush(LIST, seen)
            pipe.execute()
        assert held.commits == 0
        return [seen, client.lrange(LIST, 0, -1), client.get(OTHER)]

    assert as_one(client, body, [ROW, LIST, OTHER]) == ["starting", ["starting"], None]
    assert held.commits == 1
    assert held.reads == [[head_of(ROW), head_of(LIST), head_of(OTHER)]]
    assert (client.hgetall(ROW), client.lrange(LIST, 0, -1)) == ({"a": "starting"}, ["starting"])


@pytest.mark.feature("joined-record-step")
def test_a_body_that_raises_stores_nothing_and_neither_does_one_that_hides_a_broken_change(
    client: StoreClient,
) -> None:
    def raises() -> None:
        client.set(OTHER, "written")
        raise LookupError("no seat")

    def hides() -> None:
        client.set(OTHER, "written")
        with pytest.raises(Exception, match="WRONGTYPE"):
            client.hset(OTHER, "a", "b")

    with pytest.raises(LookupError, match="no seat"):
        as_one(client, raises)
    with pytest.raises(Exception, match="WRONGTYPE"):
        as_one(client, hides)
    assert client.get(OTHER) is None


@pytest.mark.feature("joined-record-step")
@pytest.mark.parametrize("moves", [1, 2])
def test_a_record_that_moved_runs_the_body_once_more_and_then_stores_nothing(
    client: StoreClient, held: Moving, moves: int
) -> None:
    ran: list[int] = []

    def body() -> str:
        ran.append(int(client.get(OTHER) or 0))
        client.set(ROW, f"counted {ran[-1]}")
        return f"answer {ran[-1]}"

    def move() -> None:
        held.revision += 1
        held.records[head_of(OTHER)] = Record(b'{"t":"string","x":0,"v":"%d"}' % held.revision, held.revision)

    held.before = [move] * moves
    if moves == 1:
        assert as_one(client, body, [OTHER]) == "answer 1"
        assert client.get(ROW) == "counted 1"
    else:
        with pytest.raises(Moved):
            as_one(client, body, [OTHER])
        assert client.get(ROW) is None
    assert ran == [0, 1]


@pytest.mark.feature("joined-record-step")
def test_an_unchecked_step_is_refused_only_for_a_record_it_changed(client: StoreClient, held: Moving) -> None:
    ran: list[str] = []

    def body() -> None:
        ran.append(client.get(OTHER) or "")
        client.incr(ROW)

    def move(key: str) -> Callable[[], None]:
        def moved() -> None:
            held.revision += 1
            held.records[head_of(key)] = Record(b'{"t":"string","x":0,"v":"7"}', held.revision)

        return moved

    held.before = [move(OTHER)]
    as_one(client, body, [OTHER], checked=False)
    assert (ran, client.get(ROW)) == ([""], "1")
    held.before = [move(ROW)]
    as_one(client, body, [OTHER], checked=False)
    assert (ran, client.get(ROW)) == (["", "7", "7"], "8")


@pytest.mark.feature("joined-record-step")
def test_an_error_of_a_torn_read_runs_the_body_again_and_one_of_a_whole_read_is_raised(
    client: StoreClient, held: Moving
) -> None:
    ran: list[str | None] = []

    def body() -> None:
        ran.append(client.get(OTHER))
        if len(ran) == 1:
            held.records[head_of(OTHER)] = Record(b'{"t":"string","x":0,"v":"new"}', 9)
        raise LookupError(f"seen {ran[-1]}")

    with pytest.raises(LookupError, match="seen new"):
        as_one(client, body)
    assert ran == [None, "new"]


@pytest.mark.feature("joined-record-step")
def test_another_thread_and_what_is_apart_are_stored_at_once(client: StoreClient) -> None:
    def body() -> None:
        client.set(OTHER, "joined")
        beside = Thread(target=client.set, args=(ROW, "beside"))
        beside.start()
        beside.join()
        with apart():
            client.rpush(LIST, "apart")
            assert client.get(OTHER) is None
        assert client.get(OTHER) == "joined"
        raise LookupError("undone")

    with pytest.raises(LookupError, match="undone"):
        as_one(client, body)
    assert (client.get(OTHER), client.get(ROW), client.lrange(LIST, 0, -1)) == (None, "beside", ["apart"])


@pytest.mark.feature("joined-record-step")
def test_a_long_hash_is_lent_from_its_copy_until_the_step_changes_it(client: StoreClient, held: Moving) -> None:
    client.hset(ROW, mapping=LONG)
    assert client.hgetall(ROW) == LONG
    held.asked.clear()

    def body() -> dict[str, str]:
        assert client.hgetall(ROW) == LONG
        assert held.asked == [head_of(ROW)]
        client.hset(ROW, "agent-0", "ended")
        return client.hgetall(ROW)

    assert as_one(client, body) == {**LONG, "agent-0": "ended"}
    assert client.hgetall(ROW) == {**LONG, "agent-0": "ended"}


@pytest.mark.feature("joined-record-step")
def test_a_message_of_a_joined_step_is_published_once_it_is_stored(
    client: StoreClient, held: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[tuple[str, int]] = []
    monkeypatch.setattr(record_bell, "publish", lambda bus, channel, message: published.append((message, held.commits)))

    def inner() -> None:
        client.set(OTHER, "a")

    def body() -> None:
        as_one(client, inner)
        client.publish("bell", "stored")

    as_one(client, body)
    assert published == [("stored", 1)]


@pytest.mark.feature("joined-record-step")
def test_a_client_without_joined_steps_runs_the_commands_of_a_body_one_by_one() -> None:
    kept: dict[str, str] = {}

    def body() -> None:
        kept[OTHER] = "kept"
        raise LookupError("late")

    with pytest.raises(LookupError, match="late"):
        as_one(object(), body, [OTHER])
    assert kept == {OTHER: "kept"}


@pytest.mark.feature("joined-record-step")
def test_two_clients_of_one_store_see_a_joined_step_only_once_it_is_stored(client: StoreClient, held: Moving) -> None:
    second = StoreClient(None, lambda: held)

    def body() -> str | None:
        client.set(OTHER, "joined")
        return second.get(OTHER)

    assert as_one(client, body, [OTHER]) is None
    assert second.get(OTHER) == "joined"


class Refusing:
    def acl_whoami(self) -> str:
        raise LoginRefused("the login was refused")


def test_a_server_that_refuses_is_not_taken_for_gone(held: Moving) -> None:
    client = StoreClient(Refusing(), lambda: held)
    for _ in range(2):
        with pytest.raises(LoginRefused, match="the login was refused"):
            client.acl_whoami()
