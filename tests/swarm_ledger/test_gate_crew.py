import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm_ledger import storage
from scripts.swarm_ledger.repository import sqlite
from tests.swarm_ledger import gate_crew_cases as cases

pytestmark = pytest.mark.unit
HANDLED = [{**cases.EVENTS[0], "rev": 1}]


@pytest.fixture
def repository(tmp_path: Path) -> Any:
    return cast(Any, sqlite).SQLiteLedgerRepository(tmp_path / sqlite.DATABASE)


def without_index(folder: Path) -> None:
    with closing(sqlite3.connect(folder / sqlite.DATABASE)) as connection:
        connection.execute("DROP INDEX fields_crew")


@pytest.mark.feature("ledger-hook-member-event-projection")
@pytest.mark.parametrize("case", sorted(cases.CREWS))
def test_every_owner_and_refusal_equals_the_answer_over_the_whole_crew(
    repository: Any, tmp_path: Path, case: str
) -> None:
    cases.assert_same_answers(repository, tmp_path, case)


def steps(repository: Any, folder: Path, departed: int, monkeypatch: pytest.MonkeyPatch) -> tuple[int, list[str]]:
    """The database steps, in hundreds, of one gate read over a crew with that many departed members."""
    from scripts.swarm_ledger.repository import gate_read

    monkeypatch.setattr(gate_read, "lead", lambda slug: cases.MASTER)
    slug, _ = cases.stored(repository, cases.large_crew(departed), cases.EVENTS)
    count = [0]

    def step() -> int:
        count[0] += 1
        return 0

    def watch(connection: Any) -> Any:
        connection.set_progress_handler(step, 100)
        return connection

    with cases.watched(monkeypatch, watch):
        state = storage.read_gate(folder, slug, cases.ME)
    assert state is not None
    return count[0], list(state["_meta"]["members"])


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_twelve_thousand_departed_members_cost_the_gate_no_more_than_four_hundred(
    repository: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    few, _ = steps(repository, tmp_path, 400, monkeypatch)
    many, members = steps(repository, tmp_path, cases.DEPARTED, monkeypatch)

    assert members == [cases.IDLE, cases.MASTER, cases.CLAIMANT, cases.ME]
    assert many <= few + 5


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_a_member_with_nothing_unhandled_reads_no_other_member(repository: Any, tmp_path: Path) -> None:
    crew = cases.large_crew(12)
    crew[cases.ME] = cases.idle(handled_rev=1)
    slug, _ = cases.stored(repository, crew, HANDLED)

    state = storage.read_gate(tmp_path, slug, cases.ME)

    assert state is not None
    assert list(state["_meta"]["members"]) == [cases.ME]


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_a_store_without_the_crew_index_still_reads_the_whole_crew(repository: Any, tmp_path: Path) -> None:
    slug, whole = cases.stored(repository, cases.large_crew(12), cases.EVENTS)
    without_index(tmp_path)

    state = storage.read_gate(tmp_path, slug, cases.ME)

    assert state is not None
    assert list(state["_meta"]["members"]) == list(whole["_meta"]["members"])
    for case in cases.CREWS:
        cases.assert_same_answers(repository, tmp_path, case)


@pytest.mark.feature("ledger-hook-member-event-projection")
def test_no_index_of_a_row_table_names_the_value_column_so_updates_stay_in_place(repository: Any) -> None:
    repository.import_document("indexes", cases.document({}, []))
    query = "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='fields' AND sql<>''"
    with repository.connect() as connection:
        found = dict(connection.execute(query).fetchall())
    assert {"fields_parent", "fields_claims", "fields_crew"} <= set(found)
    assert [name for name, sql in found.items() if "value" in sql.replace("'value'", "")] == []
