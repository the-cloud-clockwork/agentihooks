import copy
from typing import Any

import pytest

from scripts.swarm_ledger.repository import entry as entry_module
from scripts.swarm_ledger.repository import fragments, sqlite, writer_copy
from scripts.swarm_ledger.repository.entry import Entry
from scripts.swarm_ledger.repository.fragments import document, encoded
from tests.swarm_ledger.test_repository_outbox import CHAT, CLAIM, store


def test_writer_copy_shares_only_stamp_records_and_public_copy_is_independent():
    stamp = {"at": 10, "rev": 2, "by": "reader"}
    state = {
        "_meta": {"rev": 2, "stamps": {"tasks/t1/done": stamp}, "events": [{"rev": 2}]},
        "tasks": [{"id": "t1", "comments": [{"text": "kept"}]}],
    }
    entry = Entry(2, None, state)
    writing = entry.for_write()
    assert writing == state
    assert list(writing) == list(state)
    assert list(writing["_meta"]) == list(state["_meta"])
    assert writing is not state
    assert writing["_meta"] is not state["_meta"]
    assert writing["_meta"]["stamps"] is not state["_meta"]["stamps"]
    assert writing["_meta"]["stamps"]["tasks/t1/done"] is stamp
    writing["_meta"]["stamps"]["tasks/t1/done"] = {"at": 20, "rev": 3, "by": "writer"}
    writing["_meta"]["events"][0]["rev"] = 3
    writing["tasks"][0]["comments"][0]["text"] = "changed"
    assert state["_meta"]["stamps"]["tasks/t1/done"] == {"at": 10, "rev": 2, "by": "reader"}
    assert state["_meta"]["events"] == [{"rev": 2}]
    assert state["tasks"][0]["comments"] == [{"text": "kept"}]
    public = entry.mutable()
    public["_meta"]["stamps"]["tasks/t1/done"]["at"] = 30
    assert stamp["at"] == 10


@pytest.mark.parametrize("outcome", ["success", "refused", "rollback"])
def test_writes_leave_the_previous_cached_state_unchanged(tmp_path, monkeypatch, outcome):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    with repo.connect() as connection:
        previous = repo._entry(connection, "ledger")
    before = copy.deepcopy(previous.state)
    assert before["_meta"]["stamps"]

    if outcome == "rollback":

        def broken(slug, state):
            raise RuntimeError("summary failed")

        monkeypatch.setattr(sqlite, "summarize", broken)
        with pytest.raises(RuntimeError, match="summary failed"):
            repo.apply_ops("ledger", ops=[CHAT])
        monkeypatch.undo()
        assert repo.get_document("ledger") == before
        assert sqlite.SQLiteLedgerRepository(repo.path).get_document("ledger") == before
    elif outcome == "refused":
        _, rejected = repo.apply_ops("ledger", changes=[{"path": "tasks/missing/done", "value": True}])
        assert rejected == ["tasks/missing/done"]
    else:
        written, rejected = repo.apply_ops("ledger", ops=[CHAT])
        assert rejected == []
        assert written["_meta"]["rev"] > before["_meta"]["rev"]
    assert previous.state == before


def test_atomic_refusal_restores_stamps_after_an_earlier_operation_wrote_one(tmp_path):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    with repo.connect() as connection:
        previous = repo._entry(connection, "ledger")
    before = copy.deepcopy(previous.state)
    ops = [
        {"op": "plan_add", "id": "plan", "by": "planner", "plan": "new", "title": "New plan"},
        {
            "op": "phase_update",
            "id": "changed",
            "by": "planner",
            "item": "phases/p1",
            "fields": {"title": "Changed"},
        },
        {
            "op": "phase_update",
            "id": "refused",
            "by": "planner",
            "item": "phases/missing",
            "fields": {"title": "Missing"},
        },
    ]
    written, rejected = repo.apply_ops("ledger", ops=ops)
    assert rejected == ["plan", "changed", "refused"]
    assert written["phases"] == before["phases"]
    assert written["plans"] == before["plans"]
    assert written["_meta"]["stamps"] == before["_meta"]["stamps"]
    assert previous.state == before


def containers(value: object, found: dict) -> dict:
    if isinstance(value, (dict, list)):
        found[id(value)] = value
        for item in value.values() if isinstance(value, dict) else value:
            containers(item, found)
    return found


def cached(repo):
    with repo.connect() as connection:
        return repo._entry(connection, "ledger")


def test_a_write_holds_an_independent_writer_copy_for_the_next_write(tmp_path):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    repo.apply_ops("ledger", ops=[CHAT])
    entry = cached(repo)
    held = entry.writer
    assert held == entry.state
    assert list(held) == list(entry.state)
    assert list(held["_meta"]) == list(entry.state["_meta"])
    stamps = {id(record) for record in entry.state["_meta"]["stamps"].values()}
    assert set(containers(held, {})) & set(containers(entry.state, {})) <= stamps
    before = copy.deepcopy(entry.state)
    for task in held["tasks"]:
        task["title"] = "changed by the writer"
    held["chat"].append({"id": "m9", "text": "writer only"})
    held["_meta"]["events"].clear()
    assert entry.state == before
    assert entry.for_write() is held
    assert entry.writer is None
    assert entry.for_write() is not held


def test_writes_through_held_copies_store_what_a_fresh_reader_loads(tmp_path):
    repo = store(tmp_path)
    for op in (CLAIM, CHAT, {**CHAT, "id": "m2", "text": "again"}):
        repo.apply_ops("ledger", ops=[op])
        entry = cached(repo)
        assert entry.writer == entry.state
        assert sqlite.SQLiteLedgerRepository(repo.path).get_document("ledger") == repo.get_document("ledger")
    assert [message["text"] for message in repo.get_document("ledger")["chat"]][-2:] == ["hello", "again"]


def test_the_held_copy_shares_stored_stamp_records_and_the_next_write_reuses_their_fragments(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    entry = cached(repo)
    stored = entry.fragments.parts["_meta"].parts["stamps"]
    held = entry.writer["_meta"]["stamps"]
    assert held is not entry.state["_meta"]["stamps"] and held == entry.state["_meta"]["stamps"]
    assert all(held[key] is part.value for key, part in stored.parts.items())
    dumped = []
    dumps = fragments.orjson.dumps
    monkeypatch.setattr(fragments.orjson, "dumps", lambda value: dumped.append(value) or dumps(value))
    repo.apply_ops("ledger", ops=[CHAT])
    kept = cached(repo).fragments.parts["_meta"].parts["stamps"]
    assert stored.parts and all(kept.parts[key] is part for key, part in stored.parts.items())
    assert not any(value in stored.value.values() for value in dumped)
    assert sqlite.SQLiteLedgerRepository(repo.path).get_document("ledger") == repo.get_document("ledger")


def test_a_replaced_stamp_record_is_checked_as_a_new_leaf():
    previous = fragments.document({"_meta": {"stamps": {"a": {"rev": 1}, "b": {"rev": 1}}}})
    records = previous.value["_meta"]["stamps"]
    state = {"_meta": {"stamps": {"a": records["a"], "b": {"rev": 1.0}}}}
    updated = fragments.document(state, previous)
    stamps, old = updated.parts["_meta"].parts["stamps"].parts, previous.parts["_meta"].parts["stamps"].parts
    assert stamps["a"] is old["a"]
    assert stamps["b"] is not old["b"] and type(stamps["b"].value["rev"]) is float


@pytest.mark.parametrize("state", [{"title": "t"}, {"_meta": "scalar"}, {"_meta": {"stamps": "scalar"}}])
def test_written_leaves_a_ledger_without_stamp_records_as_it_is(state):
    published, writer = writer_copy.written(state, None)
    assert published.value == writer == state


def test_a_failed_write_gives_the_held_copy_back_and_the_next_write_lands(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    entry = cached(repo)
    assert entry.writer is not None

    def broken(slug, state):
        raise RuntimeError("summary failed")

    monkeypatch.setattr(sqlite, "summarize", broken)
    with pytest.raises(RuntimeError, match="summary failed"):
        repo.apply_ops("ledger", ops=[CHAT])
    monkeypatch.undo()
    assert cached(repo) is entry
    assert entry.writer == entry.state
    _, rejected = repo.apply_ops("ledger", ops=[CHAT])
    assert rejected == []
    assert sqlite.SQLiteLedgerRepository(repo.path).get_document("ledger") == repo.get_document("ledger")


def test_a_mutation_that_raises_gives_the_held_copy_back_unchanged(tmp_path, monkeypatch):
    from scripts.swarm_ledger import ledger_priorities

    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    entry = cached(repo)
    before = copy.deepcopy(entry.state)

    def broken(doc, ctx):
        doc["tasks"].clear()
        raise RuntimeError("derive failed")

    monkeypatch.setattr(ledger_priorities, "derive", broken)
    with pytest.raises(RuntimeError, match="derive failed"):
        repo.apply_ops("ledger", ops=[CHAT])
    monkeypatch.undo()
    assert entry.writer == entry.state == before
    repo.apply_ops("ledger", ops=[CHAT])
    assert repo.get_document("ledger")["tasks"] == before["tasks"]


def test_a_write_through_the_held_copy_copies_only_the_leaves_it_changed(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    tasks = [copy.deepcopy(task) for task in cached(repo).state["tasks"]]
    assert tasks
    copied = []
    real = writer_copy.thawed

    def counting(value):
        copied.append(value)
        return real(value)

    monkeypatch.setattr(writer_copy, "thawed", counting)
    published, _ = repo.apply_ops("ledger", ops=[CHAT], copy_state=False)
    assert published["tasks"] == tasks
    assert not [value for value in copied if isinstance(value, dict) and value in tasks]
    assert [value for value in copied if isinstance(value, dict) and value.get("text") == "hello"]
    published["chat"].clear()
    assert cached(repo).writer["chat"]


def test_a_reloaded_entry_holds_no_writer_copy_and_copies_on_write(tmp_path):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    reloaded = cached(sqlite.SQLiteLedgerRepository(repo.path))
    assert reloaded.writer is None
    writing = reloaded.for_write()
    assert writing == reloaded.state
    assert writing is not reloaded.state
    assert writing["tasks"] is not reloaded.state["tasks"]


def test_an_entry_refreshed_after_another_writer_keeps_an_independent_writer_copy(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    held = cached(repo)
    assert held.writer is not None
    other = sqlite.SQLiteLedgerRepository(repo.path)
    other.apply_ops("ledger", ops=[CHAT])
    entry = cached(repo)
    assert entry is not held
    assert held.writer is None
    writer = entry.writer
    assert writer == entry.state == other.get_document("ledger")
    assert writer["_meta"]["events"]
    stamps = {id(record) for record in entry.state["_meta"]["stamps"].values()}
    assert set(containers(writer, {})) & set(containers(entry.state, {})) <= stamps
    before = copy.deepcopy(entry.state)
    for task in writer["tasks"]:
        task["title"] = "changed by the writer"
    writer["chat"].append({"id": "m9", "text": "writer only"})
    writer["_meta"]["events"][0]["rev"] = -1
    assert entry.state == before
    copied = []
    monkeypatch.setattr(entry_module, "thawed", lambda value: copied.append(value) or value)
    assert entry.for_write() is writer
    assert copied == []


def test_an_entry_refreshed_without_a_held_copy_copies_on_write(tmp_path):
    repo = store(tmp_path)
    repo.apply_ops("ledger", ops=[CLAIM])
    reader = sqlite.SQLiteLedgerRepository(repo.path)
    assert cached(reader).writer is None
    repo.apply_ops("ledger", ops=[CHAT])
    entry = cached(reader)
    assert entry.writer is None
    reader.apply_ops("ledger", ops=[{**CHAT, "id": "m2", "text": "again"}])
    assert repo.get_document("ledger") == reader.get_document("ledger")
    assert [message["text"] for message in reader.get_document("ledger")["chat"]][-2:] == ["hello", "again"]


@pytest.mark.parametrize("held, built", [({"_meta": {}}, True), (None, True), ({"_meta": {}}, None)])
def test_refreshed_rebuilds_the_held_copy_by_the_same_paths_and_releases_it(monkeypatch, held, built):
    calls = []

    def fake(connection, slug, value, paths, ahead):
        calls.append((connection, slug, value, paths, ahead))
        return None if built is None else {**value, "paths": paths}

    reads = []
    monkeypatch.setattr(writer_copy.refresh, "read_ahead", lambda *asked: reads.append(asked) or "ahead")
    monkeypatch.setattr(writer_copy.refresh, "refreshed", fake)
    cached = Entry(1, None, {"state": 1}, writer=held)
    state, writer = writer_copy.refreshed("db", "ledger", cached, {"p"})
    assert cached.writer is None
    assert reads == [("db", "ledger", {"p"})]
    if built is None:
        assert (state, writer) == (None, None)
        assert calls == [("db", "ledger", {"state": 1}, {"p"}, "ahead")]
    elif held is None:
        assert (state, writer) == ({"state": 1, "paths": {"p"}}, None)
        assert len(calls) == 1
    else:
        assert state == {"state": 1, "paths": {"p"}}
        assert writer == {"_meta": {}, "paths": {"p"}}
        assert calls[1] == ("db", "ledger", {"_meta": {}}, {"p"}, "ahead")


def test_refreshed_reads_the_stored_events_into_the_rebuilt_copy_only_when_it_keeps_events(monkeypatch):
    monkeypatch.setattr(writer_copy.refresh, "read_ahead", lambda *asked: None)
    monkeypatch.setattr(
        writer_copy.refresh, "refreshed", lambda connection, slug, value, paths, ahead: copy.deepcopy(value)
    )
    monkeypatch.setattr(
        writer_copy, "read_events", lambda connection, slug, log: [*log, {"rev": 2, "from": (connection, slug)}]
    )
    db: Any = "db"
    held = {"_meta": {"events": [{"rev": 1}]}}
    _, writer = writer_copy.refreshed(db, "ledger", Entry(1, None, {"_meta": {}}, writer=held), {"p"})
    assert writer == {"_meta": {"events": [{"rev": 1}, {"rev": 2, "from": ("db", "ledger")}]}}
    _, plain = writer_copy.refreshed(db, "ledger", Entry(1, None, {"_meta": {}}, writer={"_meta": {"rev": 1}}), {"p"})
    assert plain == {"_meta": {"rev": 1}}


def two_states():
    old = {
        "_meta": {"rev": 1, "stamps": {"a": {"at": 1}, "b": {"at": 2}}},
        "tasks": [{"id": "t1"}, {"id": "t2"}],
        "overview": {"text": "x"},
        "chat": [{"id": "m1"}],
        "notes": [{"x": 1}],
    }
    new = copy.deepcopy(old)
    new["_meta"]["rev"] = 2
    new["_meta"]["stamps"]["b"] = {"at": 3}
    new["tasks"][1]["title"] = "changed"
    new["tasks"].append({"id": "t3"})
    new["overview"] = {"text": "y"}
    new["chat"] = []
    new["notes"] = {"x": 1}
    return old, new


def test_written_copies_changed_parts_apart_and_keeps_unchanged_parts():
    old, new = two_states()
    previous = document(old)
    published, writer = writer_copy.written(new, previous)
    fresh = document(new)
    assert published.value == new
    assert writer == new
    assert list(published.value) == list(new)
    assert list(writer["_meta"]) == list(new["_meta"])
    assert encoded(published) == encoded(fresh)
    tasks, before = published.parts["tasks"], previous.parts["tasks"]
    assert tasks.parts[0] is before.parts[0]
    assert writer["tasks"][0] is new["tasks"][0]
    stamps = published.parts["_meta"].parts["stamps"]
    assert stamps.parts["a"] is previous.parts["_meta"].parts["stamps"].parts["a"]
    assert writer["_meta"]["stamps"]["a"] is stamps.parts["a"].value
    for index in (1, 2):
        assert tasks.parts[index].signature == fresh.parts["tasks"].parts[index].signature is not None
        assert tasks.parts[index].value is not new["tasks"][index]
        assert writer["tasks"][index] is not new["tasks"][index]
        assert writer["tasks"][index] is not tasks.parts[index].value
    assert stamps.parts["b"].signature == fresh.parts["_meta"].parts["stamps"].parts["b"].signature is not None
    assert published.parts["overview"].value is not new["overview"]
    assert writer["overview"] is not new["overview"]
    assert published.parts["notes"].parts is None
    assert writer["notes"] is not new["notes"]
    records = {id(record) for record in published.value["_meta"]["stamps"].values()}
    assert set(containers(published.value, {})) & set(containers(writer, {})) == records


def test_written_without_a_previous_copies_everything_and_an_unchanged_state_is_returned_as_is():
    _, new = two_states()
    published, writer = writer_copy.written(new, None)
    assert published.value == writer == new
    assert encoded(published) == encoded(document(new))
    assert set(containers(published.value, {})) & set(containers(new, {})) == set()
    assert set(containers(writer, {})) & set(containers(new, {})) == set()
    records = {id(record) for record in published.value["_meta"]["stamps"].values()}
    assert set(containers(published.value, {})) & set(containers(writer, {})) == records
    unchanged = document(new)
    same, kept = writer_copy.written(new, unchanged)
    assert same is unchanged
    assert kept is new
