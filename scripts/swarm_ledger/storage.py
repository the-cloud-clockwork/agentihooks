import functools
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.swarm_ledger.repository import LedgerRepository, host_entries, postgres, sqlite

DATABASE = sqlite.DATABASE
WalSwitch = sqlite.WalSwitch
Error = sqlite3.Error
Missing = sqlite.Missing


def shared() -> str | None:
    return postgres.url(os.environ)


def store(directory: Any) -> Any:
    """The shared database when its URL is set, else the ledger folder given."""
    address = shared()
    return postgres.Database(address) if address else directory


def fenced(directory, slug: str) -> bool:
    return sqlite.fenced(store(directory), slug)


def folder_frozen(directory) -> bool:
    return sqlite.frozen(directory)


def read_document(directory, slug: str) -> dict | None:
    return sqlite.read_document(store(directory), slug)


def read_ids(directory, slug: str, collection: str) -> tuple:
    return sqlite.read_ids(store(directory), slug, collection)


def read_flags(
    directory: object, slug: str, collections: tuple[str, ...], names: tuple[str, ...]
) -> dict[str, list[dict[str, object]]]:
    return sqlite.read_flags(store(directory), slug, collections, names)


def read_ledger(directory, slug: str, *keys: str) -> dict | None:
    return sqlite.read_ledger(store(directory), slug, *keys)


def read_gate(directory: object, slug: str, name: str) -> dict[str, Any] | None:
    from scripts.swarm_ledger.repository.gate_read import read_gate as projection

    return projection(store(directory), slug, name)


def read_prompt(
    directory: Path, slug: str, name: str, focus: tuple[str, ...]
) -> tuple[dict[str, Any] | None, dict[str, Any] | Exception | None]:
    from scripts.swarm_ledger.repository.gate_read import read_prompt as projection

    return projection(store(directory), slug, name, focus)


def read_ledgers(directory, *keys: str) -> dict:
    return sqlite.read_ledgers(store(directory), *keys)


def read_registry(directory, name: str) -> dict:
    return sqlite.read_registry(store(directory), name)


def read_slugs(directory) -> list:
    return sqlite.read_slugs(store(directory))


def ledger_life_probe(folder: Path) -> list[dict[str, Any]]:
    """A fresh database under ``folder`` holding one old summary row with no ``created_at``, as fresh_proof's
    ledger-life-leftovers check reads it."""
    return sqlite.old_row_without_created_at(folder)


def reads_commit_first(folder: Path) -> bool:
    """Whether the reads of a fresh store under ``folder`` end their transaction before they assemble, as fresh_proof's
    ledger-reads-commit-first check reads it."""
    from scripts.swarm_ledger.repository import read_probe

    return read_probe.commit_first(folder)


def prompt_reads_shared(probe: Callable[[Path, Callable[[str, dict[str, Any]], None]], bool]) -> bool:
    from scripts.swarm_ledger.repository import read_probe

    return read_probe.prompt_shared(probe)


def build(path: Path | None = None, domain: object | None = None) -> LedgerRepository:
    address = shared()
    if path is None and address:
        return postgres.PostgresLedgerRepository(
            address, domain, host_entries.Copies(host_entries.folder(os.environ), address)
        )
    return sqlite.SQLiteLedgerRepository(path, domain)


@functools.cache
def default() -> LedgerRepository:
    return build()
