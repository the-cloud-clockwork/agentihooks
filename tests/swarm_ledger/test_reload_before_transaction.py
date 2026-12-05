import sqlite3
import threading
import types
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.ledger_locks import LedgerLock
from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_sqlite import CONTENT, chat, store


@pytest.mark.feature("ledger-reload-before-transaction")
def test_a_write_waits_for_the_reload_before_opening_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    repository.create("ledger", CONTENT)
    repository.forget("ledger")
    loading, release, writing = threading.Event(), threading.Event(), threading.Event()
    original = sqlite.load

    def blocked(connection: Any, slug: str) -> dict[str, Any]:
        loading.set()
        assert release.wait(5)
        return original(connection, slug)

    def trace(statement: str) -> None:
        if statement == sqlite.BEGIN_IMMEDIATE:
            writing.set()

    monkeypatch.setattr(sqlite, "load", blocked)
    repository.trace = trace
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(repository.get_document, "ledger")
        assert loading.wait(5)
        writer = pool.submit(repository.apply_ops, "ledger", ops=[chat(1)])
        try:
            assert not writing.wait(0.3)
        finally:
            release.set()
        reader.result(timeout=5)
        state, rejected = writer.result(timeout=5)
    assert writing.is_set()
    assert rejected == []
    assert state["chat"][0]["id"] == "m1"


@pytest.mark.feature("ledger-reload-before-transaction")
def test_a_generation_race_reloads_outside_the_write_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    repository.create("ledger", CONTENT)
    domain = types.SimpleNamespace(**vars(repository.domain))
    domain.LOCK = LedgerLock()
    peer = sqlite.SQLiteLedgerRepository(repository.path, domain)
    opening = request_metrics.begin_ledger
    refreshing = repository._refreshed
    writes: list[Any] = []
    raced = False
    reloads: list[bool] = []

    def begin(connection: Any, slug: str, statement: str) -> None:
        nonlocal raced
        if not raced:
            raced = True
            peer.apply_ops(slug, ops=[chat(1)])
        opening(connection, slug, statement)
        writes.append(connection)

    def refreshed(connection: Any, slug: str, cached: Any, generation: int) -> tuple[Any, Any]:
        reloads.append(connection in writes)
        return refreshing(connection, slug, cached, generation)

    monkeypatch.setattr(request_metrics, "begin_ledger", begin)
    monkeypatch.setattr(repository, "_refreshed", refreshed)
    state, rejected = repository.apply_ops("ledger", ops=[chat(2)])
    assert raced
    assert rejected == []
    assert [message["id"] for message in state["chat"]] == ["m1", "m2"]
    assert reloads
    assert not any(reloads)


@pytest.mark.feature("ledger-reload-before-transaction")
def test_an_abandoned_export_keeps_its_completed_reload_for_the_next_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = store(tmp_path)
    source.create("ledger", CONTENT)
    repository = postgres.PostgresLedgerRepository("reload-proof", source.domain)
    export = postgres.Export()
    loading, release = threading.Event(), threading.Event()
    loads: list[str] = []
    owners: list[postgres.Export | None] = []
    original = sqlite.load

    @contextmanager
    def connect() -> Iterator[sqlite3.Connection]:
        owner = postgres.EXPORT.get()
        if owner is not None:
            owner.check()
        with source.connect() as connection:
            yield connection
            if owner is not None:
                owner.check()

    def adopted(slug: str | None = None) -> None:
        pass

    def blocked(connection: Any, slug: str) -> dict[str, Any]:
        owner = postgres.EXPORT.get()
        loads.append(slug)
        owners.append(owner)
        loading.set()
        assert release.wait(5)
        if owner is not None:
            owner.check()
        return original(connection, slug)

    def answer() -> dict[str, Any]:
        with postgres.exporting(export):
            return repository.export_document("ledger")

    monkeypatch.setattr(repository, "connect", connect)
    monkeypatch.setattr(repository, "_adopt", adopted)
    monkeypatch.setattr(sqlite, "load", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(answer)
        try:
            assert loading.wait(5)
            export.abandon()
        finally:
            release.set()
        with pytest.raises(sqlite3.OperationalError, match=postgres.ABANDONED):
            pending.result(timeout=5)
    assert owners[0] is not None
    assert owners[0] is not export
    assert repository.current("ledger").state["title"] == CONTENT["title"]
    assert loads == ["ledger"]
