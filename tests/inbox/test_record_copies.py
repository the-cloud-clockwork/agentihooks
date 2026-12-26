"""A list the store read whole is used again until its head changes, so a claim reads no note or ended agent twice."""

import json
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.inbox import record_layout, record_store
from scripts.inbox.record_layout import head_of, parts_root
from scripts.inbox.record_store import RecordStore
from scripts.inbox.records import Record, Step

KEY = "agentihooks:swarm:rig:history"
ROWS = [f"row {number}" for number in range(500)]


class Held:
    """The records of one bucket in a dict, naming every record a step asks for."""

    def __init__(self) -> None:
        self.records: dict[str, Record] = {}
        self.asked: list[str] = []
        self.revision = 0

    def get(self, key: str) -> Record:
        return self.many([key])[key]

    def many(self, keys: list[str]) -> dict[str, Record]:
        self.asked += keys
        return {key: self.records.get(key, Record(None, 0)) for key in keys}

    def at_once(self, keys: list[str]) -> tuple[dict[str, Record], bool]:
        return self.many(keys), True

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
        return self.many([key for key in self.records if key.startswith(f"{root}.")])

    def since(self, root: str, after: int, revision: int) -> dict[str, Record] | None:
        found = {key: one for key, one in self.records.items() if key.startswith(f"{root}.") and one.revision > after}
        self.asked += found
        return found

    def now_ms(self) -> int:
        return 1_800_000_000_000

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        return {}

    def verify(self, step: Step, keys: list[str]) -> None:
        assert all(self.records.get(key, Record(None, 0)) == step.read[key] for key in keys)

    def commit(self, step: Step) -> None:
        for key, write in {**step.fresh, **step.unchecked, **step.writes}.items():
            self.revision += 1
            self.records[key] = Record(write.value, self.revision)


@pytest.fixture
def held() -> Held:
    return Held()


@pytest.fixture
def store(held: Held) -> RecordStore:
    store = RecordStore(held)
    store.transact([("rpush", (KEY, *ROWS), {})])
    held.asked.clear()
    return store


def _rows(store: RecordStore, start: int = 0, key: str = KEY) -> Any:
    return store.read([("lrange", (key, start, -1), {})])[0]


@pytest.mark.feature("record-list-copies")
def test_a_list_read_whole_is_read_again_by_its_head_alone(held: Held, store: RecordStore) -> None:
    assert _rows(store) == ROWS
    assert len(held.asked) > len(ROWS)
    held.asked.clear()
    assert _rows(store) == ROWS
    assert _rows(store, -3) == ROWS[-3:]
    assert len(held.asked) == 2


@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize(
    ("change", "after"),
    [
        (("rpush", (KEY, "new"), {}), [*ROWS, "new"]),
        (("lset", (KEY, 7, "changed"), {}), [*ROWS[:7], "changed", *ROWS[8:]]),
        (("ltrim", (KEY, 5, -1), {}), ROWS[5:]),
        (("delete", (KEY,), {}), []),
        (("lpush", (KEY, "new"), {}), ["new", *ROWS]),
    ],
)
def test_a_changed_list_is_never_answered_from_its_copy(store: RecordStore, change: Any, after: list[str]) -> None:
    assert _rows(store) == ROWS
    store.transact([change])
    assert _rows(store) == after
    assert _rows(store) == after


@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize("extra", [0, 1000])
def test_a_list_that_changed_is_read_again_by_its_changed_elements_alone(
    held: Held, store: RecordStore, extra: int
) -> None:
    key, rows = f"{KEY}-long", [f"row {number}" for number in range(500 + extra)]
    store.transact([("rpush", (key, *rows), {})])
    assert _rows(store, key=key) == rows
    for number in range(3):
        store.transact([("rpush", (key, f"new {number}"), {}), ("ltrim", (key, 1, -1), {})])
        store.transact([("lset", (key, 7 + number, f"changed {number}"), {})])
        rows = [*rows[1:], f"new {number}"]
        rows[7 + number] = f"changed {number}"
        held.asked.clear()
        assert _rows(store, key=key) == rows
        assert len(held.asked) <= 5
    held.asked.clear()
    assert _rows(store, key=key) == rows
    assert len(held.asked) == 1


@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize(
    ("changes", "after"),
    [
        ([("ltrim", (KEY, 0, -2), {}), ("rpush", (KEY, "again"), {})], [*ROWS[:-1], "again"]),
        ([("ltrim", (KEY, 1, -1), {}), ("lpush", (KEY, "again"), {})], ["again", *ROWS[1:]]),
        ([("lset", (KEY, number, "x"), {}) for number in range(100)], ["x"] * 100 + ROWS[100:]),
        ([("lset", (KEY, 7, "once"), {}), ("lset", (KEY, 7, "twice"), {})], [*ROWS[:7], "twice", *ROWS[8:]]),
    ],
)
def test_an_element_name_used_again_is_read_again(store: RecordStore, changes: list[Any], after: list[str]) -> None:
    store.transact([("lset", (KEY, 0, ROWS[0]), {})])
    assert _rows(store) == ROWS
    for change in changes:
        store.transact([change])
    assert _rows(store) == after


@pytest.mark.feature("record-list-copies")
def test_a_list_an_older_release_changed_is_read_whole(held: Held, store: RecordStore) -> None:
    def older(value: str) -> None:
        store.transact([("lset", (KEY, 7, value), {})])
        head = json.loads(held.records[head_of(KEY)].value or b"")
        head.pop("e", None)
        held.records[head_of(KEY)] = Record(json.dumps(head).encode(), held.revision)

    assert _rows(store) == ROWS
    for value in ("older", "older again"):
        older(value)
        assert _rows(store) == [*ROWS[:7], value, *ROWS[8:]]
    older("last")
    store.transact([("rpush", (KEY, "new"), {})])
    assert _rows(store) == [*ROWS[:7], "last", *ROWS[8:], "new"]


@pytest.mark.feature("record-list-copies")
def test_a_read_that_saw_an_older_head_gets_nothing_of_a_newer_copy(held: Held, store: RecordStore) -> None:
    before = held.records[head_of(KEY)]
    store.transact([("rpush", (KEY, "new"), {})])
    assert _rows(store) == [*ROWS, "new"]
    held.asked.clear()
    held.records[head_of(KEY)] = before
    assert _rows(store) == ROWS
    assert len(held.asked) > len(ROWS)


@pytest.mark.feature("record-list-copies")
def test_a_hash_read_whole_is_read_again_by_its_head_alone_until_it_changes(held: Held, store: RecordStore) -> None:
    key, rows = f"{KEY}-agents", {f"agent-{number}": f"row {number}" for number in range(500)}
    store.transact([("hset", (key,), {"mapping": rows})])

    def read() -> tuple[dict[str, str], int]:
        held.asked.clear()
        [found] = store.read([("hgetall", (key,), {})])
        return found, len(held.asked)

    first, whole = read()
    assert first == rows and whole > len(rows)
    first.clear()
    assert read() == (rows, 1)
    store.transact([("hset", (key, "agent-7", "changed"), {}), ("hdel", (key, "agent-8"), {})])
    rows["agent-7"] = "changed"
    del rows["agent-8"]
    changed, again = read()
    assert changed == rows and again == 3
    assert read() == (rows, 1)
    watched = store.step()
    store.watch(watched, [key])
    held.asked.clear()
    assert store.read([("hgetall", (key,), {})], watched) == [rows]
    assert len(held.asked) >= len(rows)


def _agents(held: Held, store: RecordStore) -> tuple[dict[str, str], int]:
    held.asked.clear()
    [rows] = store.read([("hgetall", (f"{KEY}-agents",), {})])
    return rows, len(held.asked)


@pytest.fixture
def agents(held: Held, store: RecordStore) -> dict[str, str]:
    rows = {f"agent-{number}": f"row {number}" for number in range(500)}
    store.transact([("hset", (f"{KEY}-agents",), {"mapping": rows})])
    assert _agents(held, store)[0] == rows
    return rows


@pytest.mark.feature("record-list-copies")
def test_a_dropped_field_whose_mark_ended_makes_the_hash_be_read_whole_once(
    held: Held, store: RecordStore, agents: dict[str, str]
) -> None:
    before = {*held.records}
    store.transact([("hdel", (f"{KEY}-agents", "agent-7"), {})])
    [mark] = [name for name in before if held.records[name].value is None]
    del held.records[mark], agents["agent-7"]
    assert _agents(held, store) == (agents, 1 + len(agents))
    assert _agents(held, store) == (agents, 1)


@pytest.mark.feature("record-list-copies")
def test_a_changed_hash_is_read_whole_once_when_no_server_tells_what_changed(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore, agents: dict[str, str]
) -> None:
    def untold(root: str, after: int, revision: int) -> None:
        return None

    store.transact([("hset", (f"{KEY}-agents", "agent-7", "changed"), {})])
    agents["agent-7"] = "changed"
    with monkeypatch.context() as patch:
        patch.setattr(held, "since", untold)
        assert _agents(held, store) == (agents, 1 + len(agents))
    assert _agents(held, store) == (agents, 1)


@pytest.mark.feature("record-list-copies")
def test_the_names_of_a_held_hash_are_read_by_its_head_alone(
    held: Held, store: RecordStore, agents: dict[str, str]
) -> None:
    held.asked.clear()
    [names] = store.read([("hkeys", (f"{KEY}-agents",), {})])
    assert sorted(names) == sorted(agents)
    assert len(held.asked) == 1


@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize("name", ["agent-7", "a" * 130])
def test_a_long_field_that_grows_shrinks_and_goes_is_followed(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore, agents: dict[str, str], name: str
) -> None:
    monkeypatch.setattr(record_layout, "PIECE", 10)
    for value in ("a" * 35, "b" * 95, "c" * 15, "short", "d" * 45, None):
        change = (
            ("hdel", (f"{KEY}-agents", name), {}) if value is None else ("hset", (f"{KEY}-agents", name, value), {})
        )
        store.transact([change])
        agents.pop(name, None)
        agents |= {} if value is None else {name: value}
        rows, asked = _agents(held, store)
        assert rows == agents == _agents(held, RecordStore(held))[0]
        assert asked < 20


@pytest.mark.feature("record-list-copies")
def test_the_end_of_a_list_is_no_copy_of_it(held: Held, store: RecordStore) -> None:
    assert _rows(store, -3) == ROWS[-3:]
    assert _rows(store) == ROWS


@pytest.mark.feature("record-list-copies")
def test_a_read_under_watch_uses_no_copy(held: Held, store: RecordStore) -> None:
    assert _rows(store) == ROWS
    watched = store.step()
    store.watch(watched, [KEY])
    held.asked.clear()
    assert store.read([("lrange", (KEY, 0, -1), {})], watched) == [ROWS]
    assert len(held.asked) >= len(ROWS)


@pytest.mark.feature("record-list-copies")
def test_a_list_that_changes_during_a_read_is_the_only_one_read_again(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore
) -> None:
    other = f"{KEY}-other"
    store.transact([("rpush", (other, *ROWS), {})])
    held.asked.clear()
    verify = held.verify

    def changed(step: Step, keys: list[str]) -> None:
        monkeypatch.setattr(held, "verify", verify)
        store.transact([("rpush", (other, "new"), {})])
        raise StateConflict

    monkeypatch.setattr(held, "verify", changed)
    assert store.read([("lrange", (key, 0, -1), {}) for key in (KEY, other)]) == [ROWS, [*ROWS, "new"]]
    element = parts_root(KEY, "").rstrip(".")
    assert sum(key.startswith(f"{element}.") for key in held.asked) == len(ROWS)


@pytest.mark.feature("record-list-copies")
def test_a_value_larger_than_all_copies_may_be_drops_no_other(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore
) -> None:
    monkeypatch.setattr(record_store, "COPIES_BYTES", 2 * sum(map(len, ROWS)))
    large = f"{KEY}-large"
    store.transact([("hset", (large,), {"mapping": {row: row * 9 for row in ROWS}})])
    assert _rows(store) == ROWS
    assert len(store.read([("hgetall", (large,), {})])[0]) == len(ROWS)
    held.asked.clear()
    assert _rows(store) == ROWS
    assert len(held.asked) == 1


@pytest.mark.feature("record-list-copies")
def test_the_copy_used_longest_ago_goes_first(monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore) -> None:
    size = sum(map(len, ROWS))
    monkeypatch.setattr(record_store, "COPIES_BYTES", 2 * size)
    others = [f"{KEY}-{number}" for number in range(2)]
    for key in others:
        store.transact([("rpush", (key, *ROWS), {})])
    for key in (KEY, others[0], KEY, others[1]):
        assert _rows(store, key=key) == ROWS
    held.asked.clear()
    assert _rows(store) == ROWS
    assert len(held.asked) == 1
    assert _rows(store, key=others[0]) == ROWS
    assert len(held.asked) > len(ROWS)


TEXT = f"{KEY}-published"
SMALL_PIECE = 64
LONG = 2 * SMALL_PIECE


@pytest.fixture
def small_pieces(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strings of LONG are split, short enough for pytest to print how two of them differ."""
    monkeypatch.setattr(record_layout, "STRING_BYTES", SMALL_PIECE)
    monkeypatch.setattr(record_layout, "PIECE", SMALL_PIECE)


def _text(held: Held, store: RecordStore) -> tuple[str | None, int]:
    held.asked.clear()
    [found] = store.read([("get", (TEXT,), {})])
    return found, len(held.asked)


@pytest.mark.feature("record-list-copies")
@pytest.mark.usefixtures("small_pieces")
def test_a_long_string_is_read_again_by_its_head_alone_until_it_changes(held: Held, store: RecordStore) -> None:
    whole = 3
    for value in ("a" * LONG, "b" * LONG):
        store.transact([("set", (TEXT, value), {})])
        assert _text(held, store) == (value, whole)
        assert _text(held, store) == (value, 1)
        store.transact([("expire", (TEXT, 60), {})])
        assert _text(held, store) == (value, whole)
        assert _text(held, store) == (value, 1)
    store.transact([("set", (TEXT, "short"), {})])
    assert _text(held, store) == ("short", 1)
    store.transact([("delete", (TEXT,), {})])
    assert _text(held, store) == (None, 1)


@pytest.mark.feature("record-list-copies")
@pytest.mark.usefixtures("small_pieces")
def test_a_long_string_written_again_and_again_leaves_one_copy(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore
) -> None:
    monkeypatch.setattr(record_store, "COPIES_BYTES", sum(map(len, ROWS)) + LONG + LONG // 2)
    assert _rows(store) == ROWS
    for letter in "abcd":
        store.transact([("set", (TEXT, letter * LONG), {})])
        assert _text(held, store)[0] == letter * LONG
    held.asked.clear()
    assert _rows(store) == ROWS
    assert len(held.asked) == 1


@pytest.mark.feature("record-list-copies")
@pytest.mark.usefixtures("small_pieces")
def test_a_long_string_with_a_missing_piece_leaves_no_copy(held: Held, store: RecordStore) -> None:
    store.transact([("set", (TEXT, "a" * LONG), {})])
    [name, *_] = [name for name in held.records if name.startswith(parts_root(TEXT, "").rstrip("."))]
    piece = held.records.pop(name)
    assert len(_text(held, store)[0] or "") < LONG
    held.records[name] = piece
    assert _text(held, store)[0] == "a" * LONG


@pytest.mark.feature("record-list-copies")
@pytest.mark.usefixtures("small_pieces")
def test_a_long_string_in_a_joined_step_comes_from_its_copy_until_the_step_changes_it(
    held: Held, store: RecordStore
) -> None:
    store.transact([("set", (TEXT, "a" * LONG), {})])
    assert _text(held, store)[0] == "a" * LONG

    def body() -> list[Any]:
        [before] = store.read([("get", (TEXT,), {})])
        asked = len(held.asked)
        store.transact([("set", (TEXT, "b" * LONG), {})])
        return [before, asked, *store.read([("get", (TEXT,), {})])]

    held.asked.clear()
    assert store.as_one(body, [TEXT], checked=True) == ["a" * LONG, 1, "b" * LONG]
    assert _text(held, store)[0] == "b" * LONG


@pytest.mark.feature("record-list-copies")
@pytest.mark.usefixtures("small_pieces")
def test_a_long_string_under_watch_uses_no_copy(held: Held, store: RecordStore) -> None:
    store.transact([("set", (TEXT, "a" * LONG), {})])
    assert _text(held, store)[0] == "a" * LONG
    watched = store.step()
    store.watch(watched, [TEXT])
    held.asked.clear()
    assert store.read([("get", (TEXT,), {})], watched) == ["a" * LONG]
    assert len(held.asked) >= 2


def _parts(held: Held) -> dict[str, dict[str, float]]:
    root = parts_root(f"{KEY}-waiting", "").rstrip(".")
    return {
        name: json.loads(record.value)
        for name, record in held.records.items()
        if record.value is not None and name.startswith(f"{root}.")
    }


def _waiting(held: Held, store: RecordStore) -> tuple[list[tuple[str, float]], int]:
    held.asked.clear()
    [rows] = store.read([("zrange", (f"{KEY}-waiting", 0, -1), {"withscores": True})])
    return rows, len(held.asked)


@pytest.fixture
def waiting(store: RecordStore) -> list[tuple[str, float]]:
    scores = {f"job-{number}": float(number) for number in range(500)}
    store.transact([("zadd", (f"{KEY}-waiting", scores), {})])
    return [*scores.items()]


@pytest.mark.feature("record-list-copies")
def test_a_sorted_set_that_changed_is_read_again_by_its_changed_parts_alone(
    held: Held, store: RecordStore, waiting: list[tuple[str, float]]
) -> None:
    first, whole = _waiting(held, store)
    assert first == waiting and whole > 200
    assert _waiting(held, store) == (first, 1)
    store.transact([("zadd", (f"{KEY}-waiting", {"new": -1.0}), {}), ("zrem", (f"{KEY}-waiting", "job-7"), {})])
    changed, again = _waiting(held, store)
    assert changed == [("new", -1.0), *(row for row in first if row[0] != "job-7")]
    assert again <= 4
    assert _waiting(held, store) == (changed, 1)


@pytest.mark.feature("record-list-copies")
@pytest.mark.parametrize("marked", [True, False])
def test_a_sorted_set_part_that_emptied_leaves_the_copy_even_when_its_mark_ended(
    held: Held, store: RecordStore, waiting: list[tuple[str, float]], marked: bool
) -> None:
    assert _waiting(held, store)[0] == waiting
    name, members = next(row for row in _parts(held).items() if len(row[1]) == 1)
    store.transact([("zrem", (f"{KEY}-waiting", *members), {})])
    if not marked:
        del held.records[name]
    assert _waiting(held, store)[0] == [row for row in waiting if row[0] not in members]


@pytest.mark.feature("record-list-copies")
def test_a_sorted_set_is_read_whole_when_no_server_tells_what_changed(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore, waiting: list[tuple[str, float]]
) -> None:
    def untold(root: str, after: int, revision: int) -> None:
        return None

    _, whole = _waiting(held, store)
    monkeypatch.setattr(held, "since", untold)
    store.transact([("zadd", (f"{KEY}-waiting", {"new": 900.0}), {})])
    rows, again = _waiting(held, store)
    assert rows == [*waiting, ("new", 900.0)] and again >= whole


@pytest.mark.feature("record-list-copies")
def test_a_store_that_forgets_its_copies_reads_everything_again(held: Held, store: RecordStore) -> None:
    assert _rows(store) == ROWS
    store.forget()
    held.asked.clear()
    assert _rows(store) == ROWS
    assert len(held.asked) > len(ROWS)


@pytest.mark.feature("record-list-copies")
def test_a_read_under_way_while_the_copies_are_forgotten_leaves_none_behind(
    monkeypatch: pytest.MonkeyPatch, held: Held, store: RecordStore, waiting: list[tuple[str, float]]
) -> None:
    _, whole = _waiting(held, store)
    since = held.since

    def forgotten(root: str, after: int, revision: int) -> dict[str, Record] | None:
        store.forget()
        return since(root, after, revision)

    monkeypatch.setattr(held, "since", forgotten)
    store.transact([("zadd", (f"{KEY}-waiting", {"new": 900.0}), {})])
    rows = [*waiting, ("new", 900.0)]
    assert _waiting(held, store)[0] == rows
    assert _waiting(held, store) == (rows, whole)
