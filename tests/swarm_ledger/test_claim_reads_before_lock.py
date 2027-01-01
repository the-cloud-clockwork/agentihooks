"""The stored alerts and operation records a hub claim reads before it waits for its ledger's lock."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks.claim_write_rows import bulky, watched
from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.api import receipts
from scripts.swarm_ledger.repository import sqlite, task_write
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.narrow_write_cases import CLAIMANT, SETTLE, TABLES, claim_op, created, rows_of, twins

SLUG = "ahead"
OPERATIONS = 1000
BOUND = 300
RIVAL = "engineer@abc123-0009"
Write = Callable[[Any, str], None]


def store(folder: Path) -> Any:
    return SQLiteLedgerRepository(folder / "ledger.sqlite3")


def grown(document: dict[str, Any]) -> None:
    bulky(document, OPERATIONS)


def interposed(monkeypatch: pytest.MonkeyPatch, write: Callable[[], None]) -> None:
    """Run write once, when the next ledger write is about to wait for its lock."""
    locked, waiting = request_metrics.locked, [write]

    def first(lock: Any) -> Any:
        if waiting:
            waiting.pop()()
        return locked(lock)

    monkeypatch.setattr(request_metrics, "locked", first)


def quiet(repository: Any, slug: str) -> None:
    pass


def said(repository: Any, slug: str) -> None:
    repository.apply_ops(slug, ops=[{"op": "add", "id": "note", "thread": "chat", "text": "said meanwhile"}])


def recorded(repository: Any, slug: str) -> None:
    """Another writer's request, whose operation record takes the place of the oldest one in a full ring."""

    def kept(doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply_op: Any) -> bool:
        accepted = bool(apply_op(doc, op, ctx))
        receipts.store(ctx.meta, "meanwhile", "e" * 64, {op["id"]: accepted})
        ctx.dirty = True
        return accepted

    op = {"op": "add", "id": "other", "thread": "tasks/t2/comments", "text": "a comment", "by": "swarm"}
    repository.apply_ops(slug, ops=[op], gate=SimpleNamespace(apply=kept))


def raised(repository: Any, slug: str) -> None:
    op = {"op": "alert_raise", "id": "raise", "by": "swarm", "source": "merge", "text": "raised meanwhile"}
    repository.apply_ops(slug, ops=[op])


def closed(repository: Any, slug: str) -> None:
    op = {"op": "alert_close", "id": "close", "by": "boss", "target": "al-5-299", "outcome": "done meanwhile"}
    repository.apply_ops(slug, ops=[op])


def claimed(repository: Any, slug: str) -> None:
    op = claim_op(id="rival")
    repository.apply_ops(slug, ops=[{**op, "fields": {**op["fields"], "claimed_by": RIVAL}}])


def emptied(repository: Any, slug: str) -> None:
    document = repository.export_document(slug)
    document["alerts"] = []
    document["_meta"]["api_operations"] = {}
    repository.import_document(slug, document, replace=True)
    said(repository, slug)


def unplaced(rows: dict[str, Any]) -> dict[str, Any]:
    """The rows without the position of each `_meta` key, which the whole write numbers anew after an import."""
    meta = task_write.encode(["_meta"])
    return {
        **rows,
        "fields": [[*row[:3], *([] if row[1] == meta else [row[3]]), *row[4:]] for row in rows["fields"]],
    }


def written_by_both(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepare: Callable[[dict[str, Any]], None],
    meanwhile: list[Write],
    compared: Callable[[dict[str, Any]], dict[str, Any]] = dict,
) -> Any:
    whole, narrow, left, right, clock = twins(lambda name: store(tmp_path / name), prepare, monkeypatch)
    clock.tick()
    for write in meanwhile:
        write(whole, left)
    whole.apply_ops(left, ops=[claim_op()])

    def rival() -> None:
        for write in meanwhile:
            write(store(tmp_path / "narrow"), right)

    interposed(monkeypatch, rival)
    written = narrow.apply_task_update(right, claim_op())
    assert compared(rows_of(narrow, right)) == compared(rows_of(whole, left))
    assert narrow.get_document(right) == store(tmp_path / "narrow").get_document(right) == whole.get_document(left)
    assert written.state["alerts"] == whole.get_document(left)["alerts"]
    return written


@pytest.mark.feature("ledger-claim-reads-before-lock")
@pytest.mark.parametrize("meanwhile", [quiet, said, recorded, raised, claimed])
def test_a_claim_holds_the_lock_for_few_rows_however_many_operations_and_alerts_are_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: Write
) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, grown)
    repository.apply_ops(SLUG, ops=[SETTLE])
    repository.current(SLUG)
    opened = watched(repository)
    interposed(monkeypatch, lambda: meanwhile(store(tmp_path), SLUG))
    written = repository.apply_task_update(SLUG, claim_op())
    assert written is not None and written.rejected == []
    assert written.task["claimed_by"] == (RIVAL if meanwhile is claimed else CLAIMANT)
    assert 0 < sum(connection.under for connection in opened) < BOUND


@pytest.mark.feature("ledger-claim-reads-before-lock")
@pytest.mark.parametrize("prepare", [grown, None])
@pytest.mark.parametrize("meanwhile", [quiet, said, recorded, raised, claimed])
def test_a_writer_between_the_read_and_the_lock_loses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Any, meanwhile: Write
) -> None:
    written = written_by_both(tmp_path, monkeypatch, prepare, [meanwhile])
    assert written.task["claimed_by"] == (RIVAL if meanwhile is claimed else CLAIMANT)


@pytest.mark.feature("ledger-claim-reads-before-lock")
@pytest.mark.parametrize("prepare", [grown, None])
def test_a_ledger_replaced_between_the_read_and_the_lock_stays_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Any
) -> None:
    written = written_by_both(tmp_path, monkeypatch, prepare, [emptied], unplaced)
    assert written.task["claimed_by"] == CLAIMANT
    assert written.state["alerts"] == []
    assert written.state["_meta"]["api_operations"] == {}


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_a_close_that_moves_every_stored_alert_between_the_read_and_the_lock_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger keeps 200 closed alerts, so one more drops the oldest and every later one takes a new position."""

    def full(document: dict[str, Any]) -> None:
        bulky(document, OPERATIONS)
        for alert in document["alerts"][:200]:
            alert["state"] = "done"

    written = written_by_both(tmp_path, monkeypatch, full, [closed])
    assert written.state["alerts"][0]["id"] == "al-5-1"
    assert written.state["alerts"][-1]["outcome"] == "done meanwhile"


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_a_claim_reads_everything_again_once_the_change_log_no_longer_reaches_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite, "CHANGES_KEPT", 1)
    monkeypatch.setattr(task_write, "CHANGES_KEPT", 1)
    written = written_by_both(tmp_path, monkeypatch, grown, [raised, recorded, said])
    assert written.state["alerts"][-1]["text"] == "raised meanwhile"


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_a_claim_reads_everything_again_when_the_ledger_was_set_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, grown)
    text = task_write.encode(["alerts", ["id", "al-5-0", 0], "text"])

    def set_back() -> None:
        with store(tmp_path).connect() as connection, connection:
            connection.execute("UPDATE ledgers SET generation=1 WHERE slug=?", (SLUG,))
            for table in TABLES:
                connection.execute(f"UPDATE {table} SET value=? WHERE path=?", ('"restored"', text))

    interposed(monkeypatch, set_back)
    written = repository.apply_task_update(SLUG, claim_op())
    assert written.task["claimed_by"] == CLAIMANT
    assert written.state["alerts"][0]["text"] == "restored"


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_a_claim_ends_its_read_before_it_opens_the_connection_it_locks(tmp_path: Path) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, grown)
    opened = watched(repository)
    assert repository.apply_task_update(SLUG, claim_op()) is not None
    assert [connection.began for connection in opened] == [False, True]
    assert [connection.beside for connection in opened] == [0, 0]


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_a_claim_looks_every_row_up_by_its_path_and_never_walks_the_ledger(tmp_path: Path) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, grown)
    asked: list[str] = []
    repository.trace = asked.append
    assert repository.apply_task_update(SLUG, claim_op()) is not None
    reads = [sql for sql in asked if sql.startswith("SELECT path, parent, key")]
    assert reads
    with store(tmp_path).connect() as connection:
        plans = [row[3] for sql in reads for row in connection.execute(f"EXPLAIN QUERY PLAN {sql}")]
    assert [plan for plan in plans if "SEARCH" in plan and "path" not in plan] == []
    assert not any(plan.startswith("SCAN") for plan in plans)


@pytest.mark.feature("ledger-claim-reads-before-lock")
def test_named_rows_read_in_several_statements_are_the_rows_read_one_by_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    created(repository, SLUG, grown)
    parts = tuple(["alerts", ["id", f"al-5-{index}", 0]] for index in range(250))
    with repository.connect() as connection:
        single: dict[str, Any] = {}
        for part in parts:
            single.update(sqlite.partial_rows(connection, SLUG, (part,)))
        assert sqlite.partial_rows(connection, SLUG, parts) == single
        paths = sorted(single)
        whole = task_write.stored_at(connection, SLUG, paths)
        monkeypatch.setattr(task_write.refresh, "CHUNK", 100)
        assert task_write.stored_at(connection, SLUG, paths) == whole == single
