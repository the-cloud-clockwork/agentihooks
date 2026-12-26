import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import sqlite
from scripts.swarm_ledger.repository.sqlite import DATABASE, Missing, SQLiteLedgerRepository
from tests.swarm_ledger.test_sqlite import document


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
