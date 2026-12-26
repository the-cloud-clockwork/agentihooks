"""The rows a hub claim fetches and assembles while it holds its ledger's lock."""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import task_write
from scripts.swarm_ledger.repository.rows import assemble, encode
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.narrow_write_cases import SETTLE, assert_same, claim_op, created

SLUG = "claimed"
MANY = 300
ALERTS = encode(["alerts"])
Prepare = Callable[[dict[str, Any]], None]


class Answer:
    """One statement's fetched rows, answering what the ledger repository asks of a cursor."""

    def __init__(self, cursor: Any) -> None:
        self.rows: list[Any] = cursor.fetchall()
        self.rowcount: int = cursor.rowcount

    def __iter__(self) -> Iterator[Any]:
        return iter(self.rows)

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[Any]:
        return self.rows


class Counted:
    """A connection that counts the rows its statements hand over."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.fetched = 0

    def execute(self, sql: str, parameters: Any = ()) -> Answer:
        answer = Answer(self.connection.execute(sql, parameters))
        self.fetched += len(answer.rows)
        return answer

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def comments(count: int) -> list[dict[str, Any]]:
    return [{"id": f"c{index}", "by": "boss", "at": 5, "text": f"word {index}"} for index in range(count)]


def quiet(document: dict[str, Any]) -> None:
    document["tasks"][1].update(state="done", done=True)
    document["tasks"][0]["depends_on"] = ["t2"]


def discussed(document: dict[str, Any]) -> None:
    quiet(document)
    document["phases"][0]["comments"] = comments(MANY)
    document["tasks"][1]["comments"] = comments(MANY)


def stamped(document: dict[str, Any]) -> None:
    quiet(document)
    stamps: dict[str, Any] = document["_meta"]["stamps"]
    stamps.update({f"tasks/t3/field{index}": {"at": 5, "rev": 1, "by": "boss"} for index in range(MANY)})


def planned(document: dict[str, Any]) -> None:
    quiet(document)
    document["plans"] = [{"id": "pl1", "title": "Plan"}]
    document["phases"][0]["plan"] = "plans/pl1"


def fetched(tmp_path: Path, prepare: Prepare) -> int:
    repository: Any = SQLiteLedgerRepository(tmp_path / prepare.__name__ / "ledger.sqlite3")
    created(repository, SLUG, prepare)
    repository.apply_ops(SLUG, ops=[SETTLE])
    with repository.connect() as connection, connection:
        counted = Counted(connection)
        written = task_write.update(repository, counted, SLUG, claim_op(), None)
    assert written is not None
    assert written.rejected == []
    return counted.fetched


@pytest.mark.feature("ledger-claim-write-few-rows")
@pytest.mark.parametrize("grown", [discussed, stamped])
def test_a_claim_fetches_no_more_rows_for_a_parents_comments_or_for_other_stamps(
    tmp_path: Path, grown: Prepare
) -> None:
    assert fetched(tmp_path, grown) == fetched(tmp_path, quiet)


@pytest.mark.feature("ledger-claim-write-few-rows")
@pytest.mark.parametrize("chain", [quiet, planned])
def test_a_claim_assembles_every_read_row_twice_whatever_its_parents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chain: Prepare
) -> None:
    whole: list[int] = []

    def noted(rows: dict[str, Any]) -> object:
        if ALERTS in rows:
            whole.append(len(rows))
        return assemble(rows)

    monkeypatch.setattr(task_write, "assemble", noted)
    fetched(tmp_path, chain)
    assert len(whole) == 2


@pytest.mark.feature("ledger-claim-write-few-rows")
@pytest.mark.parametrize("prepare", [discussed, stamped, planned])
def test_a_claim_under_a_discussed_parent_stores_what_the_whole_write_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Prepare
) -> None:
    def make(name: str) -> SQLiteLedgerRepository:
        return SQLiteLedgerRepository(tmp_path / name / "ledger.sqlite3")

    assert_same(make, (claim_op(), prepare, []), monkeypatch)
    kept: Any = make("narrow")
    document = kept.export_document(stored_slug(kept))
    assert len(document["phases"][0].get("comments", [])) == (MANY if prepare is discussed else 0)


def stored_slug(repository: Any) -> str:
    with repository.connect() as connection:
        return str(connection.execute("SELECT slug FROM ledgers").fetchone()[0])
