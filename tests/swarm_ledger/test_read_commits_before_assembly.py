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
