import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

import psycopg2
import pytest

from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_sqlite import CONTENT, store


@pytest.mark.feature("ledger-reload-postgres-pool")
def test_abandoned_reload_releases_postgres_pool_ownership(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = store(tmp_path)
    source.create("ledger", CONTENT)
    with source.connect() as connection:
        state = sqlite.load(connection, "ledger")
    repository = postgres.PostgresLedgerRepository("reload-pool-proof", source.domain)
    raw = Mock(closed=False)
    cursor = MagicMock()
    raw.cursor.return_value = cursor
    raw.get_transaction_status.return_value = psycopg2.extensions.TRANSACTION_STATUS_IDLE
    cursor.__enter__.return_value = cursor
    cursor.fetchall.return_value = []

    def row() -> tuple[int, ...]:
        statement = cursor.execute.call_args.args[0]
        return (100, 3) if statement.startswith("SELECT current_setting(") else (1,)

    def close() -> None:
        raw.closed = True

    cursor.fetchone.side_effect = row
    raw.close.side_effect = close
    driver = Mock(return_value=raw)
    monkeypatch.setattr(psycopg2, "connect", driver)
    monkeypatch.setattr(postgres, "POOLS", {})
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_POOL_SHARE", "0.02")
    connections = postgres.pool(repository.address)
    caller = postgres.Export()
    loading, release = threading.Event(), threading.Event()
    reloads: list[postgres.Connection] = []
    loads: list[str] = []

    def blocked(connection: postgres.Connection, slug: str) -> object:
        reloads.append(connection)
        loads.append(slug)
        loading.set()
        assert release.wait(10)
        return state

    def answer() -> dict[str, Any]:
        with postgres.exporting(caller):
            return repository.export_document("ledger")

    monkeypatch.setattr(sqlite, "load", blocked)
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(answer)
        try:
            assert loading.wait(10)
            reload = reloads[0]
            assert isinstance(reload, postgres.Connection)
            owner = reload.export
            assert owner is not None
            assert owner is not caller
            assert owner.held == [raw]
            assert caller.held == []
            assert connections.cap == 2
            assert connections.opened == 1
            assert connections.exporting == 1
            with pytest.raises(sqlite3.OperationalError, match="export share exhausted"):
                connections.admit(time.monotonic())
            caller.abandon()
            raw.cancel.assert_not_called()
            assert not raw.closed
        finally:
            release.set()
        with pytest.raises(sqlite3.OperationalError, match=postgres.ABANDONED):
            pending.result(timeout=10)

    assert owner.held == []
    assert caller.held == []
    assert connections.exporting == 0
    assert connections.opened == 1
    assert connections.idle == [raw]
    assert not raw.closed
    raw.cancel.assert_not_called()
    raw.close.assert_not_called()
    assert repository.current("ledger").state["title"] == CONTENT["title"]
    assert loads == ["ledger"]
    assert driver.call_count == 1
    assert connections.idle == [raw]
    assert connections.exporting == 0
