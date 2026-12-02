import copy
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from scripts.swarm_ledger.repository import sqlite
from scripts.swarm_ledger.repository.entry import Entry
from scripts.swarm_ledger.repository.sqlite import (
    Missing,
    SQLiteLedgerRepository,
    read_document,
    read_ids,
    read_ledger,
    read_ledgers,
    read_registry,
    read_slugs,
)

CONTENT = {
    "title": "Store",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "One", "description": "d"}],
    "tasks": [
        {
            "title": "first",
            "phase": "p1",
            "lane": "eng",
            "description": "word " * 40 + "\nProof: the stored outcome passes.",
        },
        {
            "title": "second",
            "phase": "p1",
            "lane": "eng",
            "description": "word " * 40 + "\nProof: the stored outcome passes.",
        },
    ],
}


def document():
    seed = {
        "title": "Café",
        "tasks": [
            {"id": "second", "proof": {"output": "verified"}, "comments": []},
            {
                "id": "first",
                "unknown": {"a/b": [None, False, 0]},
                "comments": [
                    {"id": "c1", "text": "old", "deleted": True, "extra": [1, 2]},
                ],
            },
        ],
        "questions": [{"id": "q1", "answers": [{"id": "a1", "text": "yes"}]}],
        "artifacts": [{"id": "art", "path": "asset.svg"}],
        "artifact_trash": [{"id": "gone", "deleted_at": 10}],
        "notifications": [],
        "priorities": [],
        "extension": {"nested": {"empty": []}},
    }
    return {
        **seed,
        "_meta": {
            "rev": 1,
            "stamps": {"tasks/first/proof": {"rev": 1}},
            "events": [{"rev": 1, "id": "op", "unknown": {"x": True}}],
            "seeds": {"0": copy.deepcopy({**seed, "title": "Old"}), "1": copy.deepcopy(seed)},
            "members": {"eng": {"handled_rev": 0}},
            "unknown": [3, 4],
        },
    }


def store(tmp_path):
    return SQLiteLedgerRepository(tmp_path / "ledgers" / sqlite.DATABASE)


def writes(statements):
    return [s for s in statements if s.startswith(("INSERT", "UPDATE", "DELETE"))]


def chat(n):
    return {"op": "add", "id": f"m{n}", "thread": "chat", "text": f"message {n}"}


def test_import_exports_the_source_document_and_survives_a_restart(tmp_path):
    repo = store(tmp_path)
    state = document()
    repo.import_document("ledger", state, token="t" * 24)
    assert repo.export_document("ledger") == state
    working = repo.get_document("ledger")
    assert working["_meta"]["seeds"] == {}
    assert {**working, "_meta": {**working["_meta"], "seeds": state["_meta"]["seeds"]}} == state
    restarted = store(tmp_path)
    assert restarted.export_document("ledger") == state
    assert restarted.token("ledger") == "t" * 24
    with repo.connect() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_a_working_copy_comes_from_the_cached_state_without_parsing_the_ledger_text(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.import_document("ledger", document())
    expected = repo.get_document("ledger")
    monkeypatch.setattr(Entry, "text", property(lambda entry: pytest.fail("a read parsed the whole ledger text")))
    working = repo.get_document("ledger")
    assert working == expected
    working["tasks"][1]["comments"].append({"id": "mine"})
    working["_meta"]["rev"] = 99
    assert repo.get_document("ledger") == expected


def test_import_refuses_an_existing_ledger_unless_replacing(tmp_path):
    repo = store(tmp_path)
    repo.import_document("ledger", document())
    with pytest.raises(ValueError, match="exists"):
        repo.import_document("ledger", document())
    replaced = {**document(), "title": "Replaced"}
    repo.import_document("ledger", replaced, replace=True)
    assert repo.export_document("ledger") == replaced


def test_an_import_that_does_not_export_its_source_stores_nothing(tmp_path, monkeypatch):
    repo = store(tmp_path)
    monkeypatch.setattr(repo, "_export", lambda connection, slug: {"wrong": True})
    with pytest.raises(ValueError, match="does not export"):
        repo.import_document("ledger", document())
    assert not store(tmp_path).exists("ledger")


def test_a_refused_replacing_import_leaves_the_stored_ledger_readable(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    real = repo._export
    monkeypatch.setattr(repo, "_export", lambda connection, slug: real(connection, slug) and {"wrong": True})
    with pytest.raises(ValueError, match="does not export"):
        repo.import_document("ledger", document(), replace=True)
    assert repo.get_document("ledger")["title"] == "Store"


def test_a_reader_holding_a_cached_copy_sees_a_replace_made_by_another_process(tmp_path, monkeypatch):
    holder, other = store(tmp_path), store(tmp_path)
    holder.create("ledger", CONTENT)
    assert holder.get_document("ledger")["title"] == "Store"
    monkeypatch.setattr(holder.domain, "now_ms", lambda: 1)
    other.import_document("ledger", document(), replace=True)
    assert holder.get_document("ledger")["title"] == "Café"


def test_one_operation_writes_only_the_rows_it_changed_and_no_file(tmp_path):
    repo = store(tmp_path)
    assert repo.create("ledger", CONTENT) is True
    assert repo.create("ledger", CONTENT) is False
    statements = []
    repo.trace = statements.append
    state, rejected = repo.apply_ops("ledger", ops=[chat(1)])
    assert rejected == []
    changed = writes(statements)
    assert 0 < len(changed) < 20
    assert not any("second" in statement for statement in changed)
    assert (
        sorted(path.name for path in (tmp_path / "ledgers").iterdir() if not path.name.startswith(sqlite.DATABASE))
        == []
    )
    assert state["chat"][-1]["text"] == "message 1"


def test_every_write_leaves_rows_and_events_equal_to_the_returned_state(tmp_path, monkeypatch):
    repo = store(tmp_path)
    monkeypatch.setattr(repo.domain, "EVENTS_KEPT", 3)
    monkeypatch.setattr(repo.domain, "EVENTS_WINDOW_MS", 0)
    repo.create("ledger", CONTENT)
    operations = [
        [chat(1)],
        [{"op": "join", "id": "j1", "by": "eng"}],
        [{"op": "task_update", "id": "u1", "by": "eng", "item": "tasks/t2", "fields": {"state": "claimed"}}],
        [chat(2), chat(3)],
        [{"op": "edit", "id": "m1", "thread": "chat", "text": "edited"}],
        [{"op": "delete", "id": "m2", "thread": "chat"}],
    ]
    for ops in operations:
        state, _ = repo.apply_ops("ledger", ops=ops)
        assert store(tmp_path).get_document("ledger") == state
        assert len(state["_meta"]["events"]) <= 3
        assert store(tmp_path).export_document("ledger")["_meta"]["events"] == state["_meta"]["events"]


def test_checkbox_changes_keep_the_stale_base_guard(tmp_path):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    _, rejected = repo.apply_ops("ledger", changes=[{"path": "phases/p1/done", "value": True, "base": True}])
    assert rejected == ["phases/p1/done"]
    state, rejected = repo.apply_ops("ledger", changes=[{"path": "phases/p1/done", "value": True, "base": False}])
    assert rejected == [] and state["phases"][0]["done"] is True


def test_a_failed_mutation_rolls_back_and_the_next_write_starts_clean(tmp_path):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    before = repo.get_document("ledger")

    class Crash:
        def apply(self, doc, op, ctx, apply_op):
            apply_op(doc, op, ctx)
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError, match="crash"):
        repo.apply_ops("ledger", ops=[chat(1)], gate=Crash())
    assert repo.get_document("ledger") == before
    assert store(tmp_path).get_document("ledger") == before
    state, _ = repo.apply_ops("ledger", ops=[chat(2)])
    assert [m["id"] for m in state["chat"]] == ["m2"]


@pytest.mark.parametrize("write", ["import", "append"])
def test_an_event_without_a_revision_is_refused_before_storage(tmp_path, write):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    before = repo.get_document("ledger")
    with pytest.raises(ValueError, match="^ledger event must have a revision$"):
        if write == "import":
            doc = document()
            del doc["_meta"]["events"][0]["rev"]
            repo.import_document("ledger", doc, replace=True)
        else:

            class MissingRevision:
                def apply(self, doc, op, ctx, apply_op):
                    apply_op(doc, op, ctx)
                    del ctx.events[-1]["rev"]

            repo.apply_ops("ledger", ops=[chat(1)], gate=MissingRevision())
    assert repo.get_document("ledger") == before
    assert store(tmp_path).get_document("ledger") == before


def test_a_second_writer_invalidates_the_first_writers_copy(tmp_path):
    first, second = store(tmp_path), store(tmp_path)
    first.create("ledger", CONTENT)
    first.apply_ops("ledger", ops=[chat(1)])
    second.apply_ops("ledger", ops=[chat(2)])
    state, _ = first.apply_ops("ledger", ops=[chat(3)])
    assert [m["id"] for m in state["chat"]] == ["m1", "m2", "m3"]


def test_only_a_whole_rebuild_hands_its_freed_heap_back(tmp_path, monkeypatch):
    first, second = store(tmp_path), store(tmp_path)
    first.create("ledger", CONTENT)
    second.apply_ops("ledger", ops=[chat(1)])
    released = []
    monkeypatch.setattr(sqlite.heap, "release", lambda: released.append(True))
    assert [m["id"] for m in first.current("ledger").state["chat"]] == ["m1"]
    first.apply_ops("ledger", ops=[chat(2)])
    first.current("ledger")
    assert released == [True]


def test_a_view_hands_its_freed_heap_back_once_per_generation(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    repo.current("ledger")
    released = []
    monkeypatch.setattr(sqlite.heap, "release", lambda: released.append(True))
    assert json.loads(repo.encoded_view("ledger", json.dumps))["title"] == "Store"
    repo.encoded_view("ledger", json.dumps)
    assert released == [True]
    repo.apply_ops("ledger", ops=[chat(1)])
    repo.encoded_view("ledger", json.dumps)
    repo.encoded_view("ledger", json.dumps)
    assert released == [True, True]


@pytest.mark.feature("api-forgets-ledger-copies")
def test_forget_drops_every_cached_ledger_for_its_twins_too_and_a_read_loads_it_again(tmp_path: Path) -> None:
    repo = store(tmp_path)
    twin = repo.bound(object())
    repo.create("ledger", CONTENT)
    repo.create("other", CONTENT)
    repo.apply_ops("ledger", ops=[chat(1)])
    repo.current("other")
    assert sorted(twin.generations()) == ["ledger", "other"]
    assert repo.forget() == 2
    assert (repo.generations(), twin.generations(), repo.forget()) == ({}, {}, 0)
    assert [m["id"] for m in repo.current("ledger").state["chat"]] == ["m1"]
    assert sorted(twin.generations()) == ["ledger"]


def building_view(calls, active, peak, started, release):
    def view(state):
        calls.append(state["_meta"]["rev"])
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        started.set()
        release.wait(5)
        active[0] -= 1
        return json.dumps(state).encode()

    return view


def test_a_reader_waiting_on_a_view_build_reuses_it_instead_of_building_its_own(tmp_path):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    calls, active, peak, started, release = [], [0], [0], threading.Event(), threading.Event()
    view = building_view(calls, active, peak, started, release)
    readers = [threading.Thread(target=repo.encoded_view, args=("ledger", view)) for _ in range(2)]
    readers[0].start()
    assert started.wait(5)
    readers[1].start()
    readers[1].join(0.2)
    release.set()
    for reader in readers:
        reader.join(5)
    assert len(calls) == 1 and peak == [1]


def test_views_of_different_generations_never_build_at_once(tmp_path):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    calls, active, peak, started, release = [], [0], [0], threading.Event(), threading.Event()
    view = building_view(calls, active, peak, started, release)
    first = threading.Thread(target=repo.encoded_view, args=("ledger", view))
    first.start()
    assert started.wait(5)
    repo.apply_ops("ledger", ops=[chat(1)])
    second = threading.Thread(target=repo.encoded_view, args=("ledger", view))
    second.start()
    second.join(0.2)
    assert len(calls) == 1
    release.set()
    first.join(5)
    second.join(5)
    assert len(calls) == 2 and calls[0] != calls[1] and peak == [1]


def test_a_reader_of_an_older_revision_keeps_the_newer_copy_for_the_next_writer(tmp_path, monkeypatch):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    repo.apply_ops("ledger", ops=[chat(1)])
    with repo.connect() as reader, reader:
        reader.execute("BEGIN")
        reader.execute("SELECT generation FROM ledgers").fetchall()
        repo.apply_ops("ledger", ops=[chat(2)])
        assert [m["id"] for m in json.loads(repo._entry(reader, "ledger").text)["chat"]] == ["m1", "m2"]
    assembled = []
    monkeypatch.setattr(sqlite, "read_rows", lambda *a: assembled.append(a) or pytest.fail("reassembled"))
    state, _ = repo.apply_ops("ledger", ops=[chat(3)])
    assert [m["id"] for m in state["chat"]] == ["m1", "m2", "m3"]
    assert assembled == []


def test_a_refused_write_keeps_the_cached_copy_for_the_next_writer(tmp_path, monkeypatch):
    class Conflict:
        def apply(self, doc, op, ctx, apply_op):
            raise ValueError("revision conflict")

    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    repo.apply_ops("ledger", ops=[chat(1)])
    with pytest.raises(ValueError, match="revision conflict"):
        repo.apply_ops("ledger", ops=[chat(2)], gate=Conflict())
    monkeypatch.setattr(sqlite, "read_rows", lambda *a: pytest.fail("reassembled"))
    state, _ = repo.apply_ops("ledger", ops=[chat(3)])
    assert [m["id"] for m in state["chat"]] == ["m1", "m3"]


def test_partial_reads_return_only_the_named_parts(tmp_path):
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    repo.apply_ops("ledger", ops=[{"op": "join", "id": "j1", "by": "eng"}])
    state = repo.read("ledger", "tasks/t2", "_meta.members", "overview")
    assert set(state) == {"tasks", "_meta", "overview"}
    assert [task["id"] for task in state["tasks"]] == ["t2"]
    assert list(state["_meta"]) == ["members"] and "eng" in state["_meta"]["members"]
    events = read_ledger(tmp_path / "ledgers", "ledger", "_meta.events")["_meta"]["events"]
    assert events == repo.get_document("ledger")["_meta"]["events"]
    assert read_ledger(tmp_path / "ledgers", "ledger", "overview") == {"overview": "o"}
    assert read_ledger(tmp_path / "ledgers", "missing", "overview") is None
    assert read_ledger(tmp_path / "nowhere", "ledger", "overview") is None
    assert read_ids(tmp_path / "ledgers", "ledger", "tasks") == ("t1", "t2")
    assert read_ids(tmp_path / "nowhere", "ledger", "tasks") == ()
    assert read_registry(tmp_path / "ledgers", "bin") == {}
    with pytest.raises(Missing):
        repo.read("missing", "overview")


def test_whole_and_every_ledger_reads_need_no_writable_connection(tmp_path):
    repo = store(tmp_path)
    repo.create("zeta", CONTENT)
    repo.create("alpha", {**CONTENT, "title": "Alpha"})
    repo.apply_ops("zeta", ops=[chat(1)])
    folder = tmp_path / "ledgers"
    assert read_slugs(folder) == ["alpha", "zeta"]
    assert read_ledgers(folder, "title") == {"alpha": {"title": "Alpha"}, "zeta": {"title": "Store"}}
    assert read_document(folder, "zeta") == repo.get_document("zeta")
    assert read_document(folder, "zeta")["_meta"]["events"][-1]["kind"] == "message added"
    assert read_document(folder, "missing") is None
    with repo.connect() as connection, connection:
        for table in sqlite.TABLES:
            connection.execute(f"DELETE FROM {table} WHERE slug='alpha' AND path=?", (sqlite.ROOT,))
    assert read_ledgers(folder, "title") == {"zeta": {"title": "Store"}}
    assert read_document(folder, "alpha") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / sqlite.DATABASE).touch()
    for nowhere in (tmp_path / "nowhere", empty):
        assert read_slugs(nowhere) == []
        assert read_ledgers(nowhere, "title") == {}
        assert read_document(nowhere, "zeta") is None


def test_missing_ledgers_raise_one_error_both_lookup_and_value_callers_catch(tmp_path):
    repo = store(tmp_path)
    for call in (lambda: repo.get_document("missing"), lambda: repo.export_document("missing")):
        with pytest.raises(KeyError):
            call()
        with pytest.raises(ValueError):
            call()
    assert repo.token("missing") is None
    assert repo.exists("missing") is False


def test_summaries_follow_writes_newest_first_and_carry_bin_facts(tmp_path):
    repo = store(tmp_path)
    repo.create("older", CONTENT)
    repo.create("newer", {**CONTENT, "title": "Newer"})
    repo.apply_ops("older", ops=[chat(1)])
    rows = repo.list_summaries()
    assert [row["slug"] for row in rows] == ["older", "newer"]
    assert set(rows[0]) == set(sqlite.SUMMARY_KEYS)
    assert rows[1]["title"] == "Newer" and rows[1]["open"] == 2 and rows[1]["done"] == 0
    full = repo.summaries()[0]
    assert full["finished"] is False and full["created_at"] <= full["updated_at"]
    assert json.loads(json.dumps(rows)) == rows


def test_concurrent_first_connections_set_up_the_store_once(tmp_path, monkeypatch):
    setups = []
    entered = threading.Semaphore(0)
    both = threading.Event()

    class Recording(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode=WAL":
                setups.append(threading.get_ident())
                both.wait(5)
            return super().execute(sql, *args)

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(*args, factory=Recording, **kwargs))
    repo = SQLiteLedgerRepository(tmp_path / "ledgers.sqlite3")
    set_up = repo._set_up

    def entering(connection, path):
        entered.release()
        return set_up(connection, path)

    monkeypatch.setattr(repo, "_set_up", entering)
    errors = []

    def first():
        try:
            with repo.connect() as connection:
                connection.execute("SELECT 1")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=first) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert entered.acquire(timeout=5) and entered.acquire(timeout=5)
    both.set()
    for thread in threads:
        thread.join(5)
    assert errors == []
    assert len(setups) == 1


@pytest.mark.feature("ledger-new-file-setup-waits-out-another-write-lock")
def test_a_new_store_waits_out_another_connections_write_lock_before_it_turns_on_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "ledgers.sqlite3"
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        holder.execute("ROLLBACK")

    monkeypatch.setattr(sqlite, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=pause), raising=False)
    assert SQLiteLedgerRepository(path).summaries() == []
    holder.close()
    assert pauses == [0.05]
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.feature("ledger-new-file-setup-waits-out-another-write-lock")
def test_a_write_lock_held_past_the_busy_timeout_still_fails_the_wal_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "ledgers.sqlite3"
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    clock = iter([0.0, 29.9, 30.0])
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        assert len(pauses) == 1

    monkeypatch.setattr(sqlite, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=pause))
    with closing(sqlite3.connect(path)) as connection:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            sqlite.WalSwitch(connection).turn()
    holder.close()
    assert pauses == [0.05]


@pytest.mark.feature("ledger-new-file-setup-waits-out-another-write-lock")
def test_the_wal_switch_raises_an_error_other_than_a_held_lock_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[str] = []

    class Failing:
        def execute(self, sql: str) -> None:
            executed.append(sql)
            raise sqlite3.OperationalError("disk I/O error")

    def pause(seconds: float) -> None:
        raise AssertionError(f"paused {seconds} s on an error that is not a held lock")

    monkeypatch.setattr(sqlite, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=pause))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        sqlite.WalSwitch(cast(sqlite3.Connection, Failing())).turn()
    assert executed == [sqlite.WAL]


def test_one_thread_reads_existence_credential_and_task_rows_through_one_connection(tmp_path, monkeypatch):
    writer = store(tmp_path)
    writer.create("ledger", CONTENT)
    repo = store(tmp_path)
    opened, connect = [], sqlite3.connect
    monkeypatch.setattr(
        sqlite3, "connect", lambda *args, **kwargs: opened.append(threading.get_ident()) or connect(*args, **kwargs)
    )
    generations = []

    def request():
        assert repo.exists("ledger") is True and repo.exists("other") is False
        assert repo.token("ledger") is not None and repo.token("other") is None
        with pytest.raises(Missing):
            repo.task_rows("other")
        generation, _, rows = repo.task_rows("ledger")
        assert [row["title"] for row in rows] == ["first", "second"]
        generations.append(generation)

    request()
    reads = len(opened)
    writer.apply_ops("ledger", ops=[chat(1)])
    statements = []
    repo.trace = statements.append
    request()
    assert any(statement.startswith("SELECT token FROM ledgers") for statement in statements), statements
    worker = threading.Thread(target=request)
    worker.start()
    worker.join(5)
    readers = [ident for ident in opened if ident != threading.get_ident()]
    assert generations[0] < generations[1] == generations[2]
    assert reads == 1 and len(readers) == 1


@pytest.mark.parametrize("read", ["connect", "reader"])
def test_a_store_setup_failure_closes_the_connection_it_opened(tmp_path, monkeypatch, read):
    closed = []

    class Closing(sqlite3.Connection):
        def close(self):
            closed.append(self)
            super().close()

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(*args, factory=Closing, **kwargs))
    repo = store(tmp_path)

    def refuse(connection, path):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(repo, "_set_up", refuse)
    with pytest.raises(sqlite3.OperationalError, match="disk full"):
        if read == "connect":
            with repo.connect():
                pass
        else:
            repo.exists("ledger")
    assert len(closed) == 1
