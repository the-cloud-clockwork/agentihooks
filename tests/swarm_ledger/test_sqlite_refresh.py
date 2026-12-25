import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import events, refresh, rows, sqlite
from tests.swarm_ledger.test_sqlite import CONTENT, chat, store

CLAIM = {"op": "task_update", "id": "u1", "by": "eng", "item": "tasks/t2", "fields": {"state": "claimed"}}
WRITES = {
    "task_row": [[CLAIM]],
    "new_item": [[chat(1)]],
    "edited_and_deleted_items": [[chat(1), chat(2)], [{"op": "edit", "id": "m1", "thread": "chat", "text": "e"}]],
    "member_join": [[{"op": "join", "id": "j1", "by": "eng"}]],
    "several_generations": [[chat(1)], [CLAIM], [{"op": "delete", "id": "m1", "thread": "chat"}]],
}


def whole(tmp_path):
    return store(tmp_path).current("ledger")


@pytest.mark.parametrize("writes", WRITES.values(), ids=WRITES.keys())
def test_a_foreign_write_refreshes_only_changed_rows_and_serves_the_whole_rebuild(tmp_path, monkeypatch, writes):
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.apply_ops("ledger", ops=[chat(0)])
    cached = reader.current("ledger")
    for ops in writes:
        writer.apply_ops("ledger", ops=ops)
    rebuilds = []
    original = sqlite.load
    monkeypatch.setattr(sqlite, "load", lambda *a: rebuilds.append(a) or original(*a))
    served = reader.current("ledger")
    assert rebuilds == []
    expected = whole(tmp_path)
    assert served.generation == expected.generation
    assert served.text == expected.text
    assert served.state == expected.state
    assert served.fragments.parts["phases"] is cached.fragments.parts["phases"]
    state, _ = reader.apply_ops("ledger", ops=[chat(9)])
    assert state == whole(tmp_path).state


def test_a_foreign_task_write_refreshes_the_task_and_its_events(tmp_path):
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.current("ledger")
    written, _ = writer.apply_ops("ledger", ops=[CLAIM])
    served = reader.current("ledger").state
    assert served["tasks"][1]["state"] == "claimed"
    assert served["_meta"]["events"] == written["_meta"]["events"]


def test_a_foreign_task_update_rereads_only_the_reached_keys_of_an_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.apply_ops("ledger", ops=[chat(0), CLAIM])
    reader.current("ledger")
    writer.apply_ops("ledger", ops=[{**CLAIM, "fields": {"state": "done"}}])
    parents: list[str] = []
    original = refresh.child_rows

    def spied(connection: sqlite3.Connection, slug: str, parent: str) -> list[Any]:
        parents.append(parent)
        return original(connection, slug, parent)

    monkeypatch.setattr(refresh, "child_rows", spied)
    served = reader.current("ledger")
    assert refresh.encode(["_meta", "stamps"]) not in parents
    assert served.state == whole(tmp_path).state
    assert list(served.state["_meta"]["stamps"]) == list(whole(tmp_path).state["_meta"]["stamps"])


def test_a_generation_without_its_change_record_falls_back_to_the_whole_rebuild(tmp_path, monkeypatch):
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.current("ledger")
    writer.apply_ops("ledger", ops=[chat(1)])
    writer.apply_ops("ledger", ops=[CLAIM])
    with sqlite3.connect(writer.path) as connection:
        connection.execute("DELETE FROM row_changes WHERE generation=(SELECT MIN(generation) FROM row_changes)")
    rebuilds = []
    original = sqlite.load
    monkeypatch.setattr(sqlite, "load", lambda *a: rebuilds.append(a) or original(*a))
    served = reader.current("ledger")
    assert len(rebuilds) == 1
    assert served.text == whole(tmp_path).text


def test_a_replaced_ledger_falls_back_to_the_whole_rebuild(tmp_path, monkeypatch):
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.current("ledger")
    writer.import_document("ledger", {**json.loads(reader.current("ledger").text), "title": "New"}, replace=True)
    rebuilds = []
    original = sqlite.load
    monkeypatch.setattr(sqlite, "load", lambda *a: rebuilds.append(a) or original(*a))
    assert reader.current("ledger").state["title"] == "New"
    assert len(rebuilds) == 1


def test_change_records_keep_only_recent_generations(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite, "CHANGES_KEPT", 2)
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    for n in range(4):
        repo.apply_ops("ledger", ops=[chat(n)])
    generation = repo.current("ledger").generation
    with sqlite3.connect(repo.path) as connection:
        kept = [row[0] for row in connection.execute("SELECT generation FROM row_changes ORDER BY generation")]
    assert kept == [generation - 1, generation]


def test_a_write_past_the_recorded_path_limit_falls_back_to_the_whole_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "PATHS_KEPT", 1)
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.current("ledger")
    writer.apply_ops("ledger", ops=[chat(1)])
    rebuilds = []
    original = sqlite.load
    monkeypatch.setattr(sqlite, "load", lambda *a: rebuilds.append(a) or original(*a))
    served = reader.current("ledger")
    assert len(rebuilds) == 1
    assert served.text == whole(tmp_path).text


@pytest.mark.parametrize(("kept", "whole_rebuilds"), [(2, 0), (1, 1)])
def test_a_reader_refreshes_only_while_its_gap_fits_the_kept_generations(tmp_path, monkeypatch, kept, whole_rebuilds):
    monkeypatch.setattr(sqlite, "CHANGES_KEPT", kept)
    reader, writer = store(tmp_path), store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.current("ledger")
    writer.apply_ops("ledger", ops=[chat(1)])
    writer.apply_ops("ledger", ops=[CLAIM])
    rebuilds = []
    original = sqlite.load
    monkeypatch.setattr(sqlite, "load", lambda *a: rebuilds.append(a) or original(*a))
    served = reader.current("ledger")
    assert len(rebuilds) == whole_rebuilds
    assert served.text == whole(tmp_path).text


def test_changed_paths_unite_every_recorded_generation_in_the_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, "PATHS_KEPT", 2)
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    with repo.connect() as connection, connection:
        refresh.record(connection, "ledger", 11, ['["b"]', '["a"]'], 8)
        refresh.record(connection, "ledger", 12, ['["c"]'], 8)
        assert refresh.changed_paths(connection, "ledger", 10, 12, 8) == {'["a"]', '["b"]', '["c"]'}
        assert refresh.changed_paths(connection, "ledger", 11, 12, 8) == {'["c"]'}
        assert refresh.changed_paths(connection, "ledger", 9, 12, 8) is None
        assert refresh.changed_paths(connection, "ledger", 10, 12, 1) is None
        stored = connection.execute("SELECT paths FROM row_changes WHERE generation=11").fetchone()[0]
    assert stored == '["[\\"a\\"]","[\\"b\\"]"]'


def test_touched_names_each_changed_path_and_every_container_above_it():
    assert refresh.touched({'["tasks",["id","t1",0],"state"]'}) == {
        "[]",
        '["tasks"]',
        '["tasks",["id","t1",0]]',
        '["tasks",["id","t1",0],"state"]',
    }


PROBE = ["_meta", "probe"]


def probed(tmp_path: Path, probe: dict[str, Any]) -> Any:
    """A repository whose ledger stores probe under its meta object."""
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    state = repo.export_document("ledger")
    repo.import_document("ledger", {**state, "_meta": {**state["_meta"], "probe": probe}}, replace=True)
    return repo


def reread(repo: Any, old: dict[str, Any], reached: list[list[Any]]) -> dict[str, Any] | None:
    """The probe object as patched from old, given the paths under it that changed."""
    paths = {refresh.encode([*PROBE, *parts]) for parts in reached}
    with repo.connect() as connection:
        return refresh.patched(connection, "ledger", refresh.encode(PROBE), old, paths)


@pytest.mark.feature("ledger-refresh-batched-reads")
@pytest.mark.parametrize(("count", "queries_read"), [(1, 1), (2500, 1), (5001, 2)])
def test_stale_object_refresh_reads_changed_siblings_in_one_query(
    tmp_path: Path, count: int, queries_read: int
) -> None:
    stored = {f"key{index}": index for index in range(count)}
    repo = probed(tmp_path, stored)
    old = dict.fromkeys(stored, -1)
    paths = {refresh.encode([*PROBE, key]) for key in stored}
    queries: list[str] = []
    with repo.connect() as connection:
        connection.set_trace_callback(queries.append)
        refreshed = refresh.patched(connection, "ledger", refresh.encode(PROBE), old, paths)
    reads = [query for query in queries if query.startswith("SELECT")]
    assert refreshed is not None
    assert refreshed == stored
    assert list(refreshed) == list(stored)
    assert len(reads) == queries_read


@pytest.mark.feature("ledger-refresh-batched-reads")
@pytest.mark.parametrize("count", [1, 300])
def test_stale_array_refresh_looks_up_changed_children_in_one_query(tmp_path: Path, count: int) -> None:
    stored = [{"id": f"t{index}", "v": index} for index in range(count)]
    repo = probed(tmp_path, {"list": stored})
    old = [{"id": f"t{index}", "v": -1} for index in range(count)]
    paths = {refresh.encode([*PROBE, "list", ["id", f"t{index}", 0], "v"]) for index in range(count)}
    queries: list[str] = []
    with repo.connect() as connection:
        connection.set_trace_callback(queries.append)
        rows = refresh.rebuilt(connection, "ledger", refresh.encode([*PROBE, "list"]), old, paths)
    assert rows == stored
    assert len([query for query in queries if " AND path" in query]) == 1


def test_new_keys_stored_last_are_patched_in_their_stored_order(tmp_path: Path) -> None:
    stored = {"a": 1, "zeta": 2, "alpha": {"k": 1}}
    repo = probed(tmp_path, stored)
    served = reread(repo, {"a": 1}, [["zeta"], ["alpha"], ["alpha", "k"]])
    assert served == stored
    assert list(served or {}) == ["a", "zeta", "alpha"]


def test_a_changed_array_element_is_patched_and_its_siblings_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = {"list": [{"id": "x", "v": 1}, {"id": "y", "v": 2, "w": {"a": 1, "b": 2}}]}
    stored = {"list": [{"id": "x", "v": 1}, {"id": "y", "v": 2, "w": {"a": 1, "b": 3}}]}
    repo = probed(tmp_path, stored)
    parents: list[str] = []
    original = refresh.child_rows

    def spied(connection: sqlite3.Connection, slug: str, parent: str) -> list[Any]:
        parents.append(parent)
        return original(connection, slug, parent)

    monkeypatch.setattr(refresh, "child_rows", spied)
    assert reread(repo, old, [["list", ["id", "y", 0], "w", "b"]]) == stored
    assert refresh.encode([*PROBE, "list", ["id", "y", 0]]) not in parents


def test_a_reached_key_stored_as_an_array_is_reread_whatever_its_cached_shape(tmp_path: Path) -> None:
    repo = probed(tmp_path, {"m": [1]})
    assert reread(repo, {"m": {"a": 1}}, [["m", ["index", 0, 0]]]) == {"m": [1]}


LOG = [{"rev": revision, "kind": "k", "target": str(revision)} for revision in (1, 2, 2, 3)]


def logged(tmp_path: Path) -> Any:
    """A repository holding LOG as the event log of the ledger named ledger."""
    repo = store(tmp_path)
    repo.create("ledger", CONTENT)
    with repo.connect() as connection, connection:
        events.write_events(connection, "ledger", LOG)
    return repo


@pytest.mark.feature("ledger-refresh-reads-reached-rows")
def test_a_held_event_log_reads_only_the_events_added_since(tmp_path: Path) -> None:
    repo = logged(tmp_path)
    added = [{"rev": 4, "kind": "k"}, {"rev": 4, "kind": "l"}]
    queries: list[str] = []
    with repo.connect() as connection, connection:
        held = events.read_events(connection, "ledger")
        events.append_events(connection, "ledger", added, 4)
        connection.set_trace_callback(queries.append)
        served = events.read_events(connection, "ledger", held)
        read = [query for query in queries if query.startswith("SELECT value")]
        assert served == events.read_events(connection, "ledger") == [*LOG[2:], *added]
    assert served[0] is held[2]
    assert served[1] is held[3]
    assert len(read) == 1
    assert "revision>" in read[0]


@pytest.mark.feature("ledger-refresh-reads-reached-rows")
@pytest.mark.parametrize(
    "held",
    [[], [{"rev": 3}], [{"rev": 1, "kind": "k", "target": "1"}, {"kind": "legacy"}]],
    ids=["none", "short", "no-rev"],
)
def test_a_held_event_log_the_store_does_not_continue_is_read_whole(tmp_path: Path, held: list[dict[str, Any]]) -> None:
    with logged(tmp_path).connect() as connection:
        assert events.read_events(connection, "ledger", held) == LOG


@pytest.mark.feature("ledger-refresh-reads-reached-rows")
def test_a_foreign_write_refresh_reads_no_untouched_record_and_no_older_event(tmp_path: Path) -> None:
    reader: Any = store(tmp_path)
    writer = store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.apply_ops("ledger", ops=[chat(0), CLAIM])
    cached = reader.current("ledger")
    writer.apply_ops("ledger", ops=[chat(1), {**CLAIM, "fields": {"state": "done"}}])
    queries: list[str] = []
    reader.trace = queries.append
    served = reader.current("ledger")
    whole_log = [
        query for query in queries if query.startswith("SELECT value FROM events") and "revision>" not in query
    ]
    below = [query for query in queries if "parent=" in query or "parent IN" in query]
    listed = [query for query in below if "'[\"tasks\"]'" in query or "'[\"chat\"]'" in query]
    assert whole_log == []
    assert listed == []
    assert served.state == whole(tmp_path).state
    assert served.state["tasks"][0] is cached.state["tasks"][0]
    state, _ = reader.apply_ops("ledger", ops=[chat(9)])
    assert state == whole(tmp_path).state


def row_reads(queries: list[str]) -> list[str]:
    """The queries that read a ledger's row tables."""
    return [query for query in queries if any(f"FROM {table} " in query for table in rows.TABLES)]


@pytest.mark.feature("ledger-refresh-reads-rows-together")
@pytest.mark.parametrize("count", [1, 12])
@pytest.mark.parametrize("ops", [[CLAIM], [{"op": "join", "id": "j1", "by": "eng"}]], ids=["task", "member"])
def test_a_refresh_of_both_copies_reads_the_reached_rows_in_three_queries_at_most(
    tmp_path: Path, ops: list[dict[str, Any]], count: int
) -> None:
    reader: Any = store(tmp_path)
    writer = store(tmp_path)
    reader.create("ledger", CONTENT)
    reader.apply_ops("ledger", ops=[chat(0)])
    writer.apply_ops("ledger", ops=[*ops, *(chat(n) for n in range(1, count + 1))])
    queries: list[str] = []
    reader.trace = queries.append
    served = reader.current("ledger")
    assert 0 < len(row_reads(queries)) <= 3
    assert served.state == whole(tmp_path).state


@pytest.mark.feature("ledger-refresh-reads-rows-together")
def test_rows_read_ahead_hold_the_children_of_the_containers_a_change_names_or_took_a_child_from(
    tmp_path: Path,
) -> None:
    repo = probed(tmp_path, {"kept": {"a": 1}, "new": {"b": {"c": 2}}, "value": 3, "less": {"d": 4}, "plain": [5, 6]})
    changed = [["new"], ["new", "b"], ["new", "b", "c"], ["value"], ["less", "gone"], ["plain", ["index", 1, 0]]]
    paths = {refresh.encode([*PROBE, *parts]) for parts in changed}
    with repo.connect() as connection:
        ahead = refresh.read_ahead(connection, "ledger", paths)
        for parent, below in ahead.below.items():
            assert below == refresh.child_rows(connection, "ledger", parent)
    named = [["new"], ["new", "b"], ["less"], ["plain"]]
    assert set(ahead.below) == {refresh.ROOT, *(refresh.encode([*PROBE, *parts]) for parts in named)}
    assert ahead.looked == refresh.touched(paths)
    assert refresh.encode([*PROBE, "less", "gone"]) not in ahead.stored


@pytest.mark.feature("ledger-refresh-reads-rows-together")
def test_a_container_not_read_ahead_is_read_once_for_both_copies(tmp_path: Path) -> None:
    stored = {"list": [{"id": "y", "v": 2}]}
    repo = probed(tmp_path, stored)
    old = {"list": [{"id": "x", "v": 1}, {"id": "y", "v": 2}]}
    paths = {refresh.encode([*PROBE, "list", ["id", "x", 0]])}
    queries: list[str] = []
    with repo.connect() as connection:
        ahead = refresh.read_ahead(connection, "ledger", paths)
        ahead.below.clear()
        connection.set_trace_callback(queries.append)
        served = [refresh.patched(connection, "ledger", refresh.encode(PROBE), old, paths, ahead) for _ in range(2)]
    assert served == [stored, stored]
    assert len(row_reads(queries)) == 1


def relist(repo: Any, old: list[Any], reached: list[list[Any]]) -> list[Any] | None:
    """The probe list as relisted from old, given the paths under it that changed."""
    paths = {refresh.encode([*PROBE, "list", *parts]) for parts in reached}
    with repo.connect() as connection:
        return refresh.relisted(connection, "ledger", refresh.encode([*PROBE, "list"]), old, paths)


@pytest.mark.feature("ledger-refresh-reads-reached-rows")
def test_records_added_at_the_end_of_a_list_are_read_alone(tmp_path: Path) -> None:
    stored = [{"id": "x", "v": 1}, {"id": "y", "v": 2}, {"id": "a", "w": {"k": [1]}}]
    repo = probed(tmp_path, {"list": stored})
    old = [dict(stored[0])]
    reached = [
        [["id", "y", 0]],
        [["id", "y", 0], "id"],
        [["id", "y", 0], "v"],
        [["id", "a", 0]],
        [["id", "a", 0], "id"],
        [["id", "a", 0], "w"],
        [["id", "a", 0], "w", "k"],
        [["id", "a", 0], "w", "k", ["index", 0, 0]],
    ]
    served = relist(repo, old, reached)
    assert served is not None
    assert served == stored
    assert served[0] is old[0]


@pytest.mark.feature("ledger-refresh-reads-reached-rows")
@pytest.mark.parametrize(
    ("old", "reached"),
    [
        ([{"id": "x"}, {"id": "gone"}, {"id": "y"}], [[["id", "gone", 0]]]),
        ([{"id": "y"}, {"id": "x"}], [[["id", "x", 0]], [["id", "y", 0]]]),
        ([], [[["id", "y", 0]]]),
        ([{"id": "y"}], [[["id", "y", 0]]]),
        ([{"id": "x"}], [[]]),
    ],
    ids=["removed", "moved", "gap", "same-id", "list-itself"],
)
def test_a_list_changed_anywhere_but_its_end_is_reread(
    tmp_path: Path, old: list[Any], reached: list[list[Any]]
) -> None:
    repo = probed(tmp_path, {"list": [{"id": "x"}, {"id": "y"}]})
    assert relist(repo, old, reached) is None
