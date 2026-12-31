"""What the reads of a ledger store hold open while they assemble their rows, for the live check of those reads."""

import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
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
    """Whether the reads of all task rows, of one ledger, of every ledger and of a whole ledger, over a fresh store
    under ``folder``, each return the stored parts and hold no open transaction while building them."""
    reads = cast(Any, sqlite)
    used: list[sqlite3.Connection] = []
    held: list[bool] = []
    fetched, assemble = reads.fetched, reads.assemble
    load, placed = reads.load, reads.placed

    def fetching(connection: sqlite3.Connection, slug: str, keys: tuple[list[Any], ...]) -> Any:
        used.append(connection)
        return fetched(connection, slug, keys)

    def assembling(rows: dict[str, tuple[Any, ...]]) -> Any:
        held.append(any(_open(connection) for connection in used))
        return assemble(rows)

    def reading(connection: sqlite3.Connection, slug: str) -> Any:
        used.append(connection)
        return load(connection, slug)

    def placing(found: Any) -> Any:
        held.append(any(_open(connection) for connection in used))
        return placed(found)

    repository = reads.SQLiteLedgerRepository(folder / reads.DATABASE)
    repository.import_document(SLUG, {**TITLED, "tasks": TASKS, "_meta": {"rev": 1}})
    repository.forget()
    with patch.multiple(sqlite, fetched=fetching, assemble=assembling, load=reading, placed=placing):
        read = (
            repository.task_rows(SLUG)[2],
            reads.read_ledger(folder, SLUG, "title"),
            reads.read_ledgers(folder, "title"),
            repository.current(SLUG).state["tasks"],
        )
    return read == (TASKS, TITLED, {SLUG: TITLED}, TASKS) and held == [False] * 4


def prompt_shared(probe: Callable[[Path, Callable[[str, dict[str, Any]], None]], bool]) -> bool:
    reads: list[object] = []
    repository_module = cast(Any, sqlite)
    read_only = repository_module.read_only

    @contextmanager
    def counted(directory: object) -> Generator[Any]:
        reads.append(directory)
        with read_only(directory) as connection:
            yield connection

    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        repository = repository_module.SQLiteLedgerRepository(folder / sqlite.DATABASE)

        def write(slug: str, document: dict[str, Any]) -> None:
            repository.import_document(slug, document, replace=True)

        with patch.object(sqlite, "read_only", counted):
            passed = probe(folder, write)
    return passed and len(reads) == 2
