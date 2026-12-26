"""What the reads of a ledger store hold open while they assemble their rows, for the live check of those reads."""

import sqlite3
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm_ledger.repository import sqlite

SLUG = "probe"
TITLED = {"title": "Probe"}
TASKS = [{"id": "t0"}]


def _open(connection: sqlite3.Connection) -> bool:
    try:
        return connection.in_transaction
    except sqlite3.ProgrammingError:
        return False


def commit_first(folder: Path) -> bool:
    """Whether the reads of all task rows, of one ledger and of every ledger, over a fresh store under ``folder``, each
    return the stored parts and hold no open transaction while assembling them."""
    reads = cast(Any, sqlite)
    used: list[sqlite3.Connection] = []
    held: list[bool] = []
    fetched, assemble = reads.fetched, reads.assemble

    def fetching(connection: sqlite3.Connection, slug: str, keys: tuple[list[Any], ...]) -> Any:
        used.append(connection)
        return fetched(connection, slug, keys)

    def assembling(rows: dict[str, tuple[Any, ...]]) -> Any:
        held.append(any(_open(connection) for connection in used))
        return assemble(rows)

    repository = reads.SQLiteLedgerRepository(folder / reads.DATABASE)
    repository.import_document(SLUG, {**TITLED, "tasks": TASKS, "_meta": {"rev": 1}})
    repository.forget()
    with patch.object(sqlite, "fetched", fetching), patch.object(sqlite, "assemble", assembling):
        read = (
            repository.task_rows(SLUG)[2],
            reads.read_ledger(folder, SLUG, "title"),
            reads.read_ledgers(folder, "title"),
        )
    return read == (TASKS, TITLED, {SLUG: TITLED}) and held == [False, False, False]
