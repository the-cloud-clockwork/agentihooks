from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_ledger.repository import sqlite as store
from tests.swarm_ledger.test_hierarchy import CONTENT, SLUG, rows, run


@pytest.fixture
def prepared_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> store.SQLiteLedgerRepository:
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    for name in ledger_tasks.OPS:
        monkeypatch.setitem(core.EXTENSION_OPS, name, ledger_tasks)
    repository = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
    assert repository.create(SLUG, CONTENT)
    assert run(repository, "task_update", item="tasks/t2", fields={"depends_on": ["t1"]})[1] == []
    return repository


@pytest.mark.feature("ledger-hierarchy-read-before-lock")
def test_hierarchy_reads_finish_before_the_writer_lock(
    prepared_repo: store.SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(prepared_repo, "trace", statements.append)

    assert run(prepared_repo, "task_update", item="tasks/t1", fields={"description": "Renamed"})[1] == []

    locked = statements.index("BEGIN IMMEDIATE")
    reads = [
        index
        for index, statement in enumerate(statements)
        if statement.lstrip().startswith("SELECT")
        and any(table in statement for table in ("work_nodes", "work_dependencies"))
    ]
    assert len(reads) >= 2
    assert all(index < locked for index in reads)
    assert rows(prepared_repo) == hierarchy.project(prepared_repo.get_document(SLUG))


@pytest.mark.feature("ledger-hierarchy-read-before-lock")
def test_an_intervening_writer_survives_when_its_relation_is_reversed(
    prepared_repo: store.SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    competing = store.SQLiteLedgerRepository(prepared_repo.path)
    prepare = prepared_repo._prepare

    def after_preparing(slug: str) -> Any:
        result = prepare(slug)
        assert run(competing, "task_update", item="tasks/t1", fields={"description": "Another writer"})[1] == []
        assert run(competing, "task_update", item="tasks/t2", fields={"depends_on": []})[1] == []
        return result

    monkeypatch.setattr(prepared_repo, "_prepare", after_preparing)

    assert run(prepared_repo, "task_update", item="tasks/t2", fields={"depends_on": ["t1"]})[1] == []

    document = prepared_repo.get_document(SLUG)
    assert next(task for task in document["tasks"] if task["id"] == "t1")["description"] == "Another writer"
    assert rows(prepared_repo) == hierarchy.project(document)


@pytest.mark.feature("ledger-writer-fragments-after-lock")
@pytest.mark.parametrize("drifted", [False, True])
def test_a_write_that_changes_no_work_item_derives_no_relation_again(
    prepared_repo: store.SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch, drifted: bool
) -> None:
    derived: list[int] = []
    project = hierarchy.project

    def counted(state: dict[str, Any]) -> tuple[dict[str, Any], set[Any]]:
        derived.append(len(state["tasks"]))
        return project(state)

    if drifted:
        with prepared_repo.connect() as connection, connection:
            connection.execute("DELETE FROM work_nodes WHERE ledger_slug=? AND node_id='tasks/t1'", (SLUG,))
    monkeypatch.setattr(hierarchy, "project", counted)

    assert prepared_repo.apply_ops(SLUG, ops=[{"op": "join", "id": "join", "by": "eng"}])[1] == []

    assert derived == []
    document = prepared_repo.get_document(SLUG)
    assert rows(prepared_repo) == project(document)
    assert run(prepared_repo, "task_update", item="tasks/t2", fields={"depends_on": []})[1] == []
    assert len(derived) == 1
    assert rows(prepared_repo) == project(prepared_repo.get_document(SLUG))
