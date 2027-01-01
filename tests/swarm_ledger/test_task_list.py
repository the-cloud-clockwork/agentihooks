import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest

pytestmark = pytest.mark.unit


def ledger(revision: int, *titles: str) -> dict:
    tasks = [{"id": f"t{index}", "title": title, "comments": [{"id": "c"}]} for index, title in enumerate(titles)]
    return {"tasks": tasks, "_meta": {"task_revision": revision, "rev": revision + 10}}


@pytest.mark.parametrize("query", [{"state": "done"}, {"offset": 0}, {"q": "Done"}])
def test_closed_task_queries_read_the_stored_entry(query):
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import resources, routes

    doc = ledger(9, "Open")
    entry = SimpleNamespace(state=doc, views={})
    host = SimpleNamespace(
        repository=SimpleNamespace(
            current=lambda slug: entry,
            task_rows=lambda slug, since=None: (1, doc["_meta"], doc["tasks"]),
        )
    )
    try:
        expected = resources.read(doc, "tasks", query)
    except resources.APIError as error:
        with pytest.raises(resources.APIError, match=re.escape(str(error))):
            routes.ledger_read(host, "closed", "tasks", query)
    else:
        assert routes.ledger_read(host, "closed", "tasks", query) == expected


def test_a_task_list_page_is_sent_as_json(monkeypatch):
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes, task_list

    sent = []
    page = task_list.Page({"data": []})
    monkeypatch.setattr(routes, "dispatch", lambda handler, services: page)
    routes.handle(SimpleNamespace(send=lambda *reply: sent.append(reply)), None)
    assert sent == [(200, page.text(), "application/json")]


def test_a_task_list_read_after_a_replace_returns_the_new_tasks(tmp_path):
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    repository = SQLiteLedgerRepository(tmp_path / "ledger.sqlite3")
    host = SimpleNamespace(repository=repository)
    repository.import_document("again", {"title": "Again", **ledger(2, "Before")})
    assert routes.ledger_read(host, "again", "tasks", {})["data"][0]["title"] == "Before"
    time.sleep(0.002)
    repository.import_document("again", {"title": "Again", **ledger(2, "After")}, replace=True)
    assert routes.ledger_read(host, "again", "tasks", {})["data"][0]["title"] == "After"


def test_a_write_to_one_task_hashes_only_that_task_on_the_next_list_read(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import resources, routes
    from scripts.swarm_ledger.repository import refresh
    from scripts.swarm_ledger.repository.sqlite import TASKS_PATH, SQLiteLedgerRepository

    path = tmp_path / "ledger.sqlite3"
    tasks = [{"title": f"T{n}", "phase": "p1", "lane": "eng"} for n in range(200)]
    content = {"title": "One", "overview": "o", "sources": [], "phases": [{"title": "One", "description": "d"}]}
    SQLiteLedgerRepository(path).create("one", {**content, "tasks": tasks})
    reader = SimpleNamespace(repository=SQLiteLedgerRepository(path))
    before = routes.ledger_read(reader, "one", "tasks", {"limit": 100})
    comment = {"op": "add", "id": "c1", "thread": "tasks/t51/comments", "text": "Recorded evidence"}
    SQLiteLedgerRepository(path).apply_ops("one", ops=[comment])
    hashes, parents, listing = [], [], refresh.child_rows
    counting = SimpleNamespace(sha256=lambda *data: hashes.append(data) or hashlib.sha256(*data))
    monkeypatch.setattr(resources, "hashlib", counting)
    monkeypatch.setattr(refresh, "child_rows", lambda *args: parents.append(args[2]) or listing(*args))
    after = routes.ledger_read(reader, "one", "tasks", {"limit": 100})
    counted = len(hashes)
    monkeypatch.undo()
    stored = SQLiteLedgerRepository(path).read("one", "tasks")["tasks"]
    assert after["revision"] != before["revision"]
    assert after["data"][50]["comments_count"] == 1
    assert [row["revision"] for row in after["data"]] == [resources.revision(row) for row in stored[:100]]
    assert after["data"][49]["revision"] == before["data"][49]["revision"]
    assert counted <= 3, counted
    assert parents and TASKS_PATH not in parents


def test_concurrent_identical_task_list_reads_share_one_result(tmp_path):
    import threading
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    path = tmp_path / "ledger.sqlite3"
    SQLiteLedgerRepository(path).import_document("same", {"title": "Same", **ledger(2, *(f"T{n}" for n in range(50)))})
    host = SimpleNamespace(repository=SQLiteLedgerRepository(path))
    barrier, replies = threading.Barrier(8), []

    def reader():
        barrier.wait()
        replies.append(routes.ledger_read(host, "same", "tasks", {"limit": 20}))

    threads = [threading.Thread(target=reader) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(replies) == 8 and all(reply is replies[0] for reply in replies)


@pytest.mark.parametrize("writes", ["add", "remove", "move"])
def test_a_task_list_read_after_tasks_are_added_removed_or_moved_matches_the_stored_rows(tmp_path, writes):
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    path = tmp_path / "ledger.sqlite3"
    rows = [{"id": f"t{n}", "title": f"T{n}"} for n in range(6)]
    SQLiteLedgerRepository(path).import_document("moved", {"title": "Moved", **ledger(2, "x"), "tasks": rows})
    reader = SimpleNamespace(repository=SQLiteLedgerRepository(path))
    routes.ledger_read(reader, "moved", "tasks", {})
    writer = SQLiteLedgerRepository(path)
    entry = writer.current("moved")
    changed = {
        "add": [*rows, {"id": "t9", "title": "New"}],
        "remove": rows[1:],
        "move": [rows[3], *rows[:3], *rows[4:]],
    }[writes]
    with writer.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        writer._write(connection, "moved", entry, {**entry.mutable(), "tasks": changed}, [])
    stored = SQLiteLedgerRepository(path).read("moved", "tasks")["tasks"]
    assert (
        [row["id"] for row in routes.ledger_read(reader, "moved", "tasks", {})["data"]]
        == [row["id"] for row in stored]
        == [row["id"] for row in changed]
    )


def test_a_hundred_concurrent_task_list_walks_return_the_stored_pages_within_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3
    import threading
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    path = tmp_path / "ledger.sqlite3"
    SQLiteLedgerRepository(path).import_document(
        "walks", {"title": "Walks", **ledger(2, *(f"T{n}" for n in range(200)))}
    )
    repository = SQLiteLedgerRepository(path)
    host: Any = SimpleNamespace(repository=repository)
    statements: list[str] = []
    opened: list[Path] = []
    connect = sqlite3.connect

    def counted(database: Path, **options: Any) -> sqlite3.Connection:
        if database == path:
            opened.append(database)
        return connect(database, **options)

    def request(cursor: str | None, pages: list[dict[str, Any]]) -> None:
        assert repository.exists("walks") and repository.token("walks") is not None
        pages.append(
            routes.ledger_read(host, "walks", "tasks", {"limit": 20, **({"cursor": cursor} if cursor else {})})
        )

    def walk(pages: list[dict[str, Any]]) -> None:
        cursor = None
        while cursor is not None or not pages:
            served = threading.Thread(target=request, args=(cursor, pages))
            served.start()
            served.join()
            cursor = pages[-1]["next_cursor"]

    expected: list[dict[str, Any]] = []
    walk(expected)
    repository.trace = statements.append
    monkeypatch.setattr(sqlite3, "connect", counted)
    walks: list[list[dict[str, Any]]] = [[] for _ in range(100)]
    walkers = [threading.Thread(target=walk, args=(pages,)) for pages in walks]
    for walker in walkers:
        walker.start()
    for walker in walkers:
        walker.join()
    assert len(expected) == 10 and all(pages == expected for pages in walks)
    assert all(page is stored for pages in walks for page, stored in zip(pages, expected, strict=True))
    assert len(opened) <= 1000, len(opened)
    assert len(statements) <= 5 * 1000, len(statements)


def test_a_targets_read_returns_only_the_tasks_naming_that_pull_request(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

    url = "https://github.com/o/r/pull/7"
    tasks = [
        {"id": "t1", "title": "Own", "pr_url": url},
        {"id": "t2", "title": "Half", "split_pulls": ["https://github.com/o/r/pull/6", url]},
        {"id": "t3", "title": "Scope", "pull_scopes": {url: {"kind": "prerequisite"}}},
        {"id": "t4", "title": "Other", "pr_url": "https://github.com/o/r/pull/70"},
    ]
    repository = SQLiteLedgerRepository(tmp_path / "ledger.sqlite3")
    repository.import_document("one", {"title": "One", "tasks": tasks, "_meta": {"task_revision": 3, "rev": 13}})
    host: Any = SimpleNamespace(repository=repository)
    handler = SimpleNamespace(path=f"/api/v1/ledgers/one/tasks?{urlencode({'targets': url})}", headers={})
    found: Any = routes.ledger_get(handler, host, "one", "tasks")
    assert [row["title"] for row in found["data"]] == ["Own", "Half", "Scope"]
    assert found["next_cursor"] is None
    assert [row["title"] for row in routes.ledger_read(host, "one", "tasks", {})["data"]][3] == "Other"


def test_a_targets_read_returns_every_match_in_one_reply() -> None:
    from scripts.swarm_ledger.api import resources, task_list

    url = "https://github.com/o/r/pull/7"
    rows = [{"id": f"t{n}", "pr_url": url, "comments": [{"id": "c"}]} for n in range(120)]
    found = task_list.targeting(rows, url)
    assert [row["id"] for row in found["data"]] == [f"t{n}" for n in range(120)]
    assert found["next_cursor"] is None
    assert found["data"][0]["comments_count"] == 1 and "comments" not in found["data"][0]
    assert found["data"][0]["revision"] == resources.revision(rows[0])
    assert found["revision"] == resources.revision(rows)


@pytest.mark.parametrize(
    ("path", "query"),
    [
        ("phases", {"targets": "u"}),
        ("tasks", {"targets": "u", "state": "done"}),
        ("tasks", {"targets": ""}),
        ("tasks", {"targets": "u", "limit": 5}),
        ("tasks", {"targets": "u", "q": "x"}),
        ("tasks", {"targets": "u", "offset": 0}),
        ("tasks", {"targets": "u", "cursor": "a" * 64 + ":1"}),
    ],
)
def test_a_targets_read_is_refused_outside_a_plain_tasks_read(path: str, query: dict) -> None:
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.api.errors import APIError

    handler = SimpleNamespace(path=f"/api/v1/ledgers/one/{path}?{urlencode(query)}", headers={})
    services: Any = SimpleNamespace()
    with pytest.raises(APIError) as refused:
        routes.ledger_get(handler, services, "one", path)
    assert (refused.value.status, refused.value.code) == (400, "schema_invalid")
    assert query["targets"] == "" or str(refused.value) == "Only a plain tasks read takes targets"


@pytest.mark.feature("merge-priority-scoped-freeze-read")
@pytest.mark.parametrize(
    ("path", "query"),
    [
        ("tasks", {"task": "t1"}),
        ("sections/tasks", {"task": "t1"}),
        ("freezes", {"task": "t1", "state": "open"}),
        ("freezes", {"task": ""}),
        ("freezes", {"task": "t1", "limit": 5}),
        ("freezes", {"task": "t1", "q": "x"}),
        ("freezes", {"task": "t1", "offset": 0}),
        ("freezes", {"task": "t1", "cursor": "a" * 64 + ":1"}),
    ],
)
def test_a_task_scoped_freezes_read_is_refused_outside_a_plain_freezes_read(path: str, query: dict) -> None:
    from types import SimpleNamespace

    from scripts.swarm_ledger.api import routes
    from scripts.swarm_ledger.api.errors import APIError

    handler = SimpleNamespace(path=f"/api/v1/ledgers/one/{path}?{urlencode(query)}", headers={})
    services: Any = SimpleNamespace()
    with pytest.raises(APIError) as refused:
        routes.ledger_get(handler, services, "one", path)
    assert (refused.value.status, refused.value.code) == (400, "schema_invalid")
    assert query["task"] == "" or str(refused.value) == "Only a plain freezes read takes task"
