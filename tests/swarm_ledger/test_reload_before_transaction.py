import json
import sqlite3
import threading
import types
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.swarm_ledger import request_metrics
from scripts.swarm_ledger.api import mutations
from scripts.swarm_ledger.api.services import Services
from scripts.swarm_ledger.ledger_locks import LedgerLock
from scripts.swarm_ledger.repository import postgres, sqlite
from tests.swarm_ledger.test_sqlite import CONTENT, chat, store


@pytest.mark.feature("ledger-reload-before-transaction")
def test_a_write_waits_for_the_reload_before_opening_its_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    repository.create("ledger", CONTENT)
    repository.forget()
    loading, release, writing = threading.Event(), threading.Event(), threading.Event()
    original = sqlite.load

    def blocked(connection: Any, slug: str) -> object:
        loading.set()
        assert release.wait(10)
        return original(connection, slug)

    def trace(statement: str) -> None:
        if loading.is_set() and statement in (sqlite.BEGIN, sqlite.BEGIN_IMMEDIATE):
            writing.set()

    monkeypatch.setattr(sqlite, "load", blocked)
    monkeypatch.setattr(repository, "trace", trace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(repository.get_document, "ledger")
        assert loading.wait(10)
        writer = pool.submit(repository.apply_ops, "ledger", ops=[chat(1)])
        try:
            assert not writing.wait(0.3)
        finally:
            release.set()
        reader.result(timeout=10)
        state, rejected = writer.result(timeout=10)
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

    def blocked(connection: Any, slug: str) -> object:
        owner = postgres.EXPORT.get()
        loads.append(slug)
        owners.append(owner)
        loading.set()
        assert release.wait(10)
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
            assert loading.wait(10)
            export.abandon()
        finally:
            release.set()
        with pytest.raises(sqlite3.OperationalError, match=postgres.ABANDONED):
            pending.result(timeout=10)
    assert owners[0] is not None
    assert owners[0] is not export
    assert repository.current("ledger").state["title"] == CONTENT["title"]
    assert loads == ["ledger"]


@pytest.mark.feature("ledger-reload-before-transaction")
def test_preparation_does_not_hold_the_loading_lock_while_waiting_for_a_pool_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = store(tmp_path)
    repository.create("ledger", CONTENT)
    repository.forget()
    slots = threading.BoundedSemaphore(1)
    borrowed, waiting = threading.Event(), threading.Event()
    local = threading.local()
    original = repository.connect

    @contextmanager
    def connect() -> Iterator[sqlite3.Connection]:
        reading = getattr(local, "reading", False)
        if not reading:
            waiting.set()
        if not slots.acquire(timeout=10):
            raise sqlite3.OperationalError("ledger database pool capacity exhausted")
        try:
            with original() as connection:
                if reading:
                    borrowed.set()
                    assert waiting.wait(10)
                yield connection
        finally:
            slots.release()

    def read() -> dict[str, Any]:
        local.reading = True
        return repository.get_document("ledger")

    monkeypatch.setattr(repository, "connect", connect)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(read)
        assert borrowed.wait(10)
        writer = pool.submit(repository.apply_ops, "ledger", ops=[chat(1)])
        assert reader.result(timeout=30)["title"] == CONTENT["title"]
        state, rejected = writer.result(timeout=30)
    assert rejected == []
    assert state["chat"][0]["id"] == "m1"


@pytest.mark.feature("ledger-reload-before-transaction")
@pytest.mark.parametrize("kind", ["mutation", "current", "get_document", "encoded_view"])
def test_api_and_reader_entry_wait_for_the_reload_before_starting_a_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    repository = store(tmp_path)
    repository.create("ledger", CONTENT)
    repository.forget()
    loading, release, begun = threading.Event(), threading.Event(), threading.Event()
    original = sqlite.load

    def blocked(connection: Any, slug: str) -> object:
        loading.set()
        assert release.wait(10)
        return original(connection, slug)

    def trace(statement: str) -> None:
        if loading.is_set() and statement in (sqlite.BEGIN, sqlite.BEGIN_IMMEDIATE):
            begun.set()

    operations = [chat(1)]
    services = cast(Services, types.SimpleNamespace(repository=repository))
    monkeypatch.setattr(mutations, "checked", Mock(return_value=({"ops": operations}, operations)))
    monkeypatch.setattr(mutations, "gated", Mock(return_value=(None, None)))
    monkeypatch.setattr(mutations, "published", Mock())
    actions: dict[str, Callable[[], Any]] = {
        "mutation": partial(mutations.apply, services, "ledger", "", {"ops": operations}),
        "current": partial(repository.current, "ledger"),
        "get_document": partial(repository.get_document, "ledger"),
        "encoded_view": partial(repository.encoded_view, "ledger", json.dumps),
    }
    monkeypatch.setattr(sqlite, "load", blocked)
    monkeypatch.setattr(repository, "trace", trace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reader = pool.submit(repository.export_document, "ledger")
        assert loading.wait(10)
        pending = pool.submit(actions[kind])
        try:
            assert not begun.wait(0.3)
        finally:
            release.set()
        reader.result(timeout=10)
        result = pending.result(timeout=10)
    assert begun.is_set()
    if kind == "mutation":
        assert result["applied"] == ["m1"]
    else:
        assert result is not None
