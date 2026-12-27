"""The stored events a hub claim fetches when its process already holds a copy of the ledger."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks.claim_write_rows import Counted
from scripts.swarm_ledger.repository import task_write
from scripts.swarm_ledger.repository.entry import Entry
from scripts.swarm_ledger.repository.events import read_events
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.narrow_write_cases import SETTLE, claim_op, created, rows_of, twins

SLUG = "held"
MANY = 300
EVENT = {"at": 5, "by": "swarm", "kind": "commented", "target": "chat", "rev": 1}
NOTE = {"op": "add", "id": "note", "thread": "chat", "text": "said elsewhere"}


def logged(count: int) -> Callable[[dict[str, Any]], None]:
    def prepare(document: dict[str, Any]) -> None:
        document["_meta"]["events"] = [{**EVENT, "text": f"word {index}"} for index in range(count)]

    return prepare


def store(folder: Path) -> Any:
    return SQLiteLedgerRepository(folder / "ledger.sqlite3")


def fetched(folder: Path, events: int) -> int:
    repository = store(folder)
    created(repository, SLUG, logged(events))
    repository.apply_ops(SLUG, ops=[SETTLE])
    repository.current(SLUG)
    with repository.connect() as connection, connection:
        counted = Counted(connection)
        written = task_write.update(repository, counted, SLUG, claim_op(), None)
    assert written is not None and written.rejected == []
    return counted.fetched


@pytest.mark.feature("ledger-claim-write-held-events")
def test_a_claim_fetches_no_more_rows_for_a_longer_event_log(tmp_path: Path) -> None:
    assert fetched(tmp_path / "long", MANY) == fetched(tmp_path / "short", 1)


@pytest.mark.feature("ledger-claim-write-held-events")
def test_a_claim_behind_another_process_stores_what_the_whole_write_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole, narrow, left, right, clock = twins(lambda name: store(tmp_path / name), logged(MANY), monkeypatch)
    narrow.current(right)
    whole.apply_ops(left, ops=[NOTE])
    assert store(tmp_path / "narrow").apply_ops(right, ops=[NOTE])[1] == []
    clock.tick()
    whole.apply_ops(left, ops=[claim_op()])
    written = narrow.apply_task_update(right, claim_op())
    said, claimed = written.state["_meta"]["events"][-2:]
    assert (said["text"], claimed["kind"]) == (NOTE["text"], "task claimed")
    assert rows_of(narrow, right) == rows_of(whole, left)
    assert narrow.get_document(right) == store(tmp_path / "narrow").get_document(right) == whole.get_document(left)


@pytest.mark.feature("ledger-claim-write-held-events")
def test_a_claim_reads_the_whole_log_after_it_was_replaced(tmp_path: Path) -> None:
    held, other = store(tmp_path), store(tmp_path)
    created(held, SLUG, logged(MANY))
    held.current(SLUG)
    document = other.export_document(SLUG)
    for event in document["_meta"]["events"]:
        event["text"] = "rewritten"
    other.import_document(SLUG, document, replace=True)
    written = held.apply_task_update(SLUG, claim_op())
    with other.connect() as connection:
        assert written.state["_meta"]["events"] == read_events(connection, SLUG)


@pytest.mark.feature("ledger-claim-write-held-events")
def test_a_claim_reads_the_whole_log_when_the_held_copy_was_never_stored(tmp_path: Path) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, logged(MANY))
    entry = repository.current(SLUG)
    unstored = {**entry.state["_meta"]["events"][-1], "rev": entry.state["_meta"]["rev"] + 5, "text": "rolled back"}
    state = {**entry.state, "_meta": {**entry.state["_meta"], "events": [*entry.state["_meta"]["events"], unstored]}}
    repository._cache[repository._key(SLUG)] = Entry(entry.generation + 1, None, state, entry.fragments)
    written = repository.apply_task_update(SLUG, claim_op())
    with repository.connect() as connection:
        assert written.state["_meta"]["events"] == read_events(connection, SLUG)


@pytest.mark.feature("ledger-claim-write-held-events")
def test_a_claim_leaves_the_held_copy_as_it_was_read(tmp_path: Path) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, logged(MANY))
    entry = repository.current(SLUG)
    before = [dict(event) for event in entry.state["_meta"]["events"]]
    assert repository.apply_task_update(SLUG, claim_op()) is not None
    assert entry.state["_meta"]["events"] == before
