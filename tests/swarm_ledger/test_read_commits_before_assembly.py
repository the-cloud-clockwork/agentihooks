import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.repository import sqlite
from scripts.swarm_ledger.repository.sqlite import DATABASE, Missing, SQLiteLedgerRepository
from tests.swarm_ledger.test_sqlite import CONTENT, chat, document


def stored(tmp_path: Path) -> SQLiteLedgerRepository:
    repo = SQLiteLedgerRepository(tmp_path / "ledgers" / DATABASE)
    repo.import_document("ledger", document())
    return repo


def watched(repo: SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    held: list[sqlite3.Connection] = []
    seen: list[int] = []
    connect = repo.connect
    real = sqlite.assemble

    @contextmanager
    def tracked() -> Iterator[sqlite3.Connection]:
        with connect() as connection:
            held.append(connection)
            try:
                yield connection
            finally:
                held.remove(connection)

    def assemble(rows: dict[str, tuple[Any, ...]]) -> object:
        seen.append(len(held))
        return real(rows)

    monkeypatch.setattr(repo, "connect", tracked)
    monkeypatch.setattr(sqlite, "assemble", assemble)
    return seen


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_repository_read_assembles_its_rows_after_giving_back_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = stored(tmp_path)
    seen = watched(repo, monkeypatch)
    state = repo.read("ledger", "title", "_meta.members")
    assert state == {"title": "Café", "_meta": {"members": {"eng": {"handled_rev": 0}}}}
    assert seen == [0]


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_repository_read_of_the_event_log_returns_the_events_table_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = stored(tmp_path)
    seen = watched(repo, monkeypatch)
    state = repo.read("ledger", "_meta.events", "_meta.members")
    assert state == {
        "_meta": {
            "events": [{"rev": 1, "id": "op", "unknown": {"x": True}}],
            "members": {"eng": {"handled_rev": 0}},
        }
    }
    assert len(seen) == 1


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_repository_read_of_a_ledger_not_stored_is_refused_as_missing(tmp_path: Path) -> None:
    repo = stored(tmp_path)
    with pytest.raises(Missing) as caught:
        repo.read("other", "title")
    assert caught.value.args == ("other",)


def open_at_assembly(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    used: list[sqlite3.Connection] = []
    seen: list[bool] = []
    fetched = sqlite.fetched
    real = sqlite.assemble

    def fetch(connection: sqlite3.Connection, slug: str, keys: tuple[list[Any], ...]) -> Any:
        used.append(connection)
        return fetched(connection, slug, keys)

    def in_transaction(connection: sqlite3.Connection) -> bool:
        try:
            return connection.in_transaction
        except sqlite3.ProgrammingError:
            return False

    def assemble(rows: dict[str, tuple[Any, ...]]) -> object:
        seen.append(any(in_transaction(connection) for connection in used))
        return real(rows)

    monkeypatch.setattr(sqlite, "fetched", fetch)
    monkeypatch.setattr(sqlite, "assemble", assemble)
    return seen


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_read_of_all_task_rows_assembles_them_after_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = stored(tmp_path)
    expected = repo.read("ledger", "tasks")["tasks"]
    repo.forget()
    seen = open_at_assembly(monkeypatch)
    assert repo.task_rows("ledger")[2] == expected
    assert seen == [False]


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_read_only_read_of_one_ledger_assembles_it_after_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored(tmp_path)
    seen = open_at_assembly(monkeypatch)
    assert sqlite.read_ledger(tmp_path / "ledgers", "ledger", "title") == {"title": "Café"}
    assert seen == [False]


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_read_only_read_of_every_ledger_assembles_them_after_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored(tmp_path).import_document("second", {**document(), "title": "Second"})
    seen = open_at_assembly(monkeypatch)
    assert sqlite.read_ledgers(tmp_path / "ledgers", "title") == {
        "ledger": {"title": "Café"},
        "second": {"title": "Second"},
    }
    assert seen == [False, False]


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_the_fresh_check_fails_once_a_read_assembles_inside_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import ledger_reads_commit_first
    from scripts.swarm import fresh_proof
    from scripts.swarm_ledger.repository import read_probe

    assert fresh_proof.CHECKS["ledger-reads-commit-first"] is ledger_reads_commit_first.ended
    assert ledger_reads_commit_first.ended()
    assert read_probe.commit_first(tmp_path)
    fetched = sqlite.fetched

    def early(connection: sqlite3.Connection, slug: str, keys: tuple[list[Any], ...]) -> Any:
        rows, events = fetched(connection, slug, keys)
        sqlite.assemble(rows)
        return rows, events

    with monkeypatch.context() as inside:
        inside.setattr(sqlite, "fetched", early)
        assert not ledger_reads_commit_first.ended()
    with monkeypatch.context() as absent:
        absent.setattr(sqlite, "read_ledger", lambda folder, slug, *keys: None)
        assert not ledger_reads_commit_first.ended()


def within(connection: sqlite3.Connection) -> bool:
    try:
        return connection.in_transaction
    except sqlite3.ProgrammingError:
        return False


class Watched:
    """A repository that records, at each wait for a load and each document build, whether its thread's connection
    stood in a transaction, and that can hold a build until it is let go."""

    def __init__(self, repo: SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = repo
        self.own = threading.local()
        self.waits: list[bool] = []
        self.builds: list[bool] = []
        self.waiting = threading.Semaphore(0)
        self.building, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.before_wait: Callable[[], object] = lambda: None
        connect, locked, build = repo.connect, sqlite.request_metrics.locked, sqlite.document

        @contextmanager
        def connected() -> Iterator[sqlite3.Connection]:
            with connect() as connection:
                self.own.connection = connection
                yield connection

        @contextmanager
        def waited(lock: Any) -> Iterator[None]:
            if hasattr(self.own, "connection"):
                self.waits.append(within(self.own.connection))
                landing, self.before_wait = self.before_wait, lambda: None
                landing()
                self.waiting.release()
            with locked(lock):
                yield

        def built(*args: Any) -> Any:
            if hasattr(self.own, "connection"):
                self.builds.append(within(self.own.connection))
                self.building.set()
                assert self.release.wait(10)
            return build(*args)

        monkeypatch.setattr(repo, "connect", connected)
        monkeypatch.setattr(sqlite.request_metrics, "locked", waited)
        monkeypatch.setattr(sqlite, "document", built)

    def export(self, since: int = 0) -> tuple[int, str | bytes]:
        return self.repo.export_since("ledger", since, routes.export_text, routes.export_changes)


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_held_export_leaves_no_transaction_open_and_a_row_beside_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = stored(tmp_path)
    repo.forget()
    watch = Watched(repo, monkeypatch)
    watch.release.clear()
    with ThreadPoolExecutor(2) as pool:
        try:
            held = pool.submit(watch.export)
            assert watch.building.wait(10)
            assert watch.waiting.acquire(timeout=10)
            second = pool.submit(watch.export)
            assert watch.waiting.acquire(timeout=10)
            assert repo.read("ledger", "title") == {"title": "Café"}
            assert not held.done() and not second.done()
        finally:
            watch.release.set()
        assert held.result(10) == second.result(10)
    assert json.loads(held.result()[1])["data"]["title"] == "Café"
    assert (watch.waits, watch.builds) == ([False, False], [False])


@pytest.mark.feature("ledger-read-commits-before-assembly")
@pytest.mark.parametrize("read", ["current", "get_document", "encoded_view"])
def test_every_whole_read_waits_and_builds_outside_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    repo = stored(tmp_path)
    expected = repo.get_document("ledger")
    repo.forget()
    watch = Watched(repo, monkeypatch)
    found: Any = repo.encoded_view("ledger", json.dumps) if read == "encoded_view" else getattr(repo, read)("ledger")
    state = json.loads(found) if read == "encoded_view" else found if read == "get_document" else found.state
    assert state == expected
    assert (watch.waits, watch.builds) == ([False], [False])


@pytest.mark.feature("ledger-read-commits-before-assembly")
@pytest.mark.parametrize("cached", [False, True])
def test_a_write_landing_while_an_export_waits_leaves_the_export_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    path = tmp_path / "ledgers" / DATABASE
    repo = SQLiteLedgerRepository(path)
    repo.create("ledger", CONTENT)
    since = repo.generation("ledger")
    other = SQLiteLedgerRepository(path)
    if cached:
        other.apply_ops("ledger", ops=[chat(1)])
    else:
        repo.forget()
    watch = Watched(repo, monkeypatch)
    watch.before_wait = lambda: other.apply_ops("ledger", ops=[chat(2)])
    generation, text = watch.export()
    fresh = SQLiteLedgerRepository(path)
    assert (generation, text) == fresh.export_since("ledger", 0, routes.export_text, routes.export_changes)
    assert json.loads(text)["data"]["chat"][-1]["text"] == "message 2"
    assert watch.export(since) == fresh.export_since("ledger", since, routes.export_text, routes.export_changes)


@pytest.mark.feature("ledger-read-commits-before-assembly")
def test_a_whole_read_of_a_ledger_not_stored_is_refused_as_missing(tmp_path: Path) -> None:
    with pytest.raises(Missing) as caught:
        stored(tmp_path).current("other")
    assert caught.value.args == ("other",)
