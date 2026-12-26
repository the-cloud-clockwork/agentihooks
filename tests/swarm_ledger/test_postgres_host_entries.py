import sqlite3
import threading
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm_ledger import warm_writer
from scripts.swarm_ledger.repository import host_entries, postgres, sqlite

STATE = {"title": "copy", "tasks": [], "_meta": {"rev": 1, "events": []}}


@dataclass(frozen=True)
class Copy:
    generation: int
    pieces: Iterable[str]


@pytest.fixture
def connected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Any, Any, Any]:
    raw = Mock(status=0)

    def execute(sql: str, parameters: object = ()) -> None:
        raw.status = 2

    def commit() -> None:
        raw.status = 0

    raw.get_transaction_status.side_effect = lambda: raw.status
    raw.cursor.return_value.execute.side_effect = execute
    raw.cursor.return_value.fetchone.return_value = (100,)
    raw.commit.side_effect = commit
    raw.rollback.side_effect = commit
    pool = Mock()
    pool.take.return_value = raw
    monkeypatch.setattr(postgres, "pool", lambda address: pool)
    monkeypatch.setattr(sqlite, "load", lambda connection, slug: deepcopy(STATE))
    monkeypatch.setattr(sqlite, "placed", lambda found: found)
    monkeypatch.setattr(sqlite, "read_events", lambda connection, slug, held=None: [])
    copies = host_entries.Copies(tmp_path / "entries", "database")
    repository = postgres.PostgresLedgerRepository("database", copies=copies)
    return repository, postgres.Connection("database"), raw


@pytest.mark.feature("ledger-copy-after-commit")
@pytest.mark.parametrize("begin", [sqlite.BEGIN, sqlite.BEGIN_IMMEDIATE], ids=["read", "write"])
def test_a_slow_host_copy_observes_a_committed_postgres_transaction(
    begin: str, connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, connection, raw = connected
    started, release = threading.Event(), threading.Event()
    observed = []
    keep = repository.copies.keep

    def held_copy(slug: str, entry: Any, whole: bool) -> None:
        started.set()
        assert release.wait(10)
        keep(slug, entry, whole)

    def observe() -> None:
        if started.wait(10):
            observed.append((raw.status, raw.commit.call_count))
        release.set()

    monkeypatch.setattr(repository.copies, "keep", held_copy)
    observer = threading.Thread(target=observe)
    observer.start()
    try:
        with connection:
            connection.execute(begin)
            repository._entry(connection, "copy")
    finally:
        release.set()
        observer.join(10)
    assert not observer.is_alive()
    assert observed == [(0, 1)]
    stored = host_entries.read(host_entries.path(repository.copies.held, ("database", "copy")), 100)
    assert stored is not None
    assert stored[1].state == STATE


@pytest.mark.feature("ledger-read-commits-before-assembly")
@pytest.mark.parametrize("read", ["current", "export_since"])
def test_a_whole_postgres_read_is_idle_at_its_wait_and_its_build_and_saves_the_host_copy(
    connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    repository, _, raw = connected
    seen: list[tuple[str, int]] = []
    loaded, locked, document = sqlite.load, sqlite.request_metrics.locked, sqlite.document

    def load(connection: Any, slug: str) -> Any:
        seen.append(("load", raw.status))
        return loaded(connection, slug)

    def waited(lock: Any) -> Any:
        seen.append(("wait", raw.status))
        return locked(lock)

    def built(*args: Any) -> Any:
        seen.append(("build", raw.status))
        return document(*args)

    monkeypatch.setattr(sqlite, "load", load)
    monkeypatch.setattr(sqlite.request_metrics, "locked", waited)
    monkeypatch.setattr(sqlite, "document", built)
    if read == "current":
        assert repository.current("copy").state == STATE
    else:
        assert repository.export_since("copy", 0, lambda fragments, parts: b"whole", Mock()) == (100, b"whole")
    assert seen == [("wait", 0), ("load", 2), ("build", 0)]
    monkeypatch.undo()
    stored = host_entries.read(host_entries.path(repository.copies.held, ("database", "copy")), 100)
    assert stored is not None
    assert stored[1].state == STATE


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_rolled_back_entry_is_never_written_to_the_host(connected: tuple[Any, Any, Any]) -> None:
    repository, connection, raw = connected
    with pytest.raises(RuntimeError, match="rollback"):
        with connection:
            connection.execute(sqlite.BEGIN)
            repository._entry(connection, "copy")
            raise RuntimeError("rollback")
    connection.commit()
    assert raw.rollback.call_count == 1
    assert not repository.copies.held.exists()


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_failed_commit_discards_the_pending_host_copy(connected: tuple[Any, Any, Any]) -> None:
    repository, connection, raw = connected
    raw.commit.side_effect = sqlite3.OperationalError("commit refused")
    with pytest.raises(sqlite3.OperationalError, match="commit refused"), connection:
        connection.execute(sqlite.BEGIN)
        repository._entry(connection, "copy")
    raw.commit.side_effect = None
    connection.commit()
    assert not repository.copies.held.exists()


@pytest.mark.feature("ledger-copy-after-commit")
def test_closing_without_commit_discards_the_pending_host_copy(connected: tuple[Any, Any, Any]) -> None:
    repository, connection, _ = connected
    connection.execute(sqlite.BEGIN)
    repository._entry(connection, "copy")
    connection.close()
    assert not repository.copies.held.exists()


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_purge_drops_the_copy_after_its_queued_save(
    connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, connection, raw = connected
    monkeypatch.setattr(sqlite.outbox, "write", lambda *args: None)
    drop = repository.copies.drop
    observed = []

    def dropping(slug: str) -> None:
        observed.append((raw.status, raw.commit.call_count))
        drop(slug)

    monkeypatch.setattr(repository.copies, "drop", dropping)
    with connection:
        connection.execute(sqlite.BEGIN_IMMEDIATE)
        repository.purge("copy", connection)
    assert observed == [(0, 1)]
    assert not host_entries.path(repository.copies.held, ("database", "copy")).exists()


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_deferred_older_copy_never_replaces_a_newer_generation(tmp_path: Path) -> None:
    copies = host_entries.Copies(tmp_path / "entries", "database")
    copies.keep("copy", Copy(generation=200, pieces='{"new":true}'), True)
    copies.keep("copy", Copy(generation=100, pieces='{"old":true}'), True)
    assert copies.generations == {"copy": 200}
    stored = host_entries.read(host_entries.path(copies.held, ("database", "copy")), 200)
    assert stored is not None
    assert stored[1].state == {"new": True}


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_successful_commit_runs_each_pending_host_copy_once(
    connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, connection, _ = connected
    saved = Mock(wraps=repository.copies.keep)
    monkeypatch.setattr(repository.copies, "keep", saved)
    with connection:
        connection.execute(sqlite.BEGIN)
        repository._entry(connection, "copy")
    connection.commit()
    assert saved.call_count == 1


@pytest.mark.feature("ledger-copy-after-commit")
def test_a_rolled_back_purge_keeps_its_committed_host_copy(
    connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, connection, _ = connected
    repository.copies.keep("copy", Copy(100, '{"saved":true}'), True)
    monkeypatch.setattr(repository.copies, "adopt", lambda slug, generation: None)
    monkeypatch.setattr(sqlite.outbox, "write", lambda *args: None)
    with pytest.raises(RuntimeError, match="rollback"), connection:
        connection.execute(sqlite.BEGIN_IMMEDIATE)
        repository.purge("copy", connection)
        raise RuntimeError("rollback")
    stored = host_entries.read(host_entries.path(repository.copies.held, ("database", "copy")), 100)
    assert stored is not None
    assert stored[1].state == {"saved": True}


@pytest.mark.feature("ledger-copy-after-commit")
def test_adoption_cannot_lower_a_newer_deferred_copy_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = host_entries.Copies(tmp_path / "entries", "database")
    copies.keep("copy", Copy(100, '{"old":true}'), True)
    read = host_entries.read

    def read_then_save(file: Path, generation: int) -> tuple[int, sqlite.Entry] | None:
        held = read(file, generation)
        copies.keep("copy", Copy(200, '{"new":true}'), True)
        return held

    monkeypatch.setattr(host_entries, "read", read_then_save)
    adopted = copies.adopt("copy", 200)
    assert adopted is not None
    assert adopted.generation == 100
    copies.keep("copy", Copy(150, '{"intermediate":true}'), True)
    stored = read(host_entries.path(copies.held, ("database", "copy")), 200)
    assert stored is not None
    assert stored[0] == 200
    assert stored[1].state == {"new": True}
    assert copies.generations == {"copy": 200}


@pytest.mark.feature("ledger-copy-after-commit")
def test_adoption_during_a_save_preserves_the_newer_host_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copies = host_entries.Copies(tmp_path / "entries", "database")
    copies.keep("copy", Copy(100, '{"old":true}'), True)
    write = host_entries.write

    def write_then_adopt(file: Path, generation: int, text: Iterable[str]) -> None:
        write(file, generation, text)
        if generation == 200:
            write(file, 300, '{"external":true}')
            adopted = copies.adopt("copy", 300)
            assert adopted is not None
            assert adopted.generation == 300

    monkeypatch.setattr(host_entries, "write", write_then_adopt)
    copies.keep("copy", Copy(200, '{"pending":true}'), True)
    copies.keep("copy", Copy(250, '{"intermediate":true}'), True)
    stored = host_entries.read(host_entries.path(copies.held, ("database", "copy")), 300)
    assert stored is not None
    assert stored[0] == 300
    assert stored[1].state == {"external": True}
    assert copies.generations == {"copy": 300}


@pytest.fixture
def held_save(connected: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, Path]:
    """The event that lets a started host copy save go on, and the file it writes."""
    copies = connected[0].copies
    release, keep = threading.Event(), copies.keep

    def held(slug: str, entry: Any, whole: bool) -> None:
        assert release.wait(10)
        keep(slug, entry, whole)

    monkeypatch.setattr(copies, "keep", held)
    return release, host_entries.path(copies.held, ("database", "copy"))


@pytest.mark.feature("ledger-writer-copy-behind-reply")
def test_a_warm_writer_goes_on_before_its_host_copy_is_saved_and_saves_it_before_it_ends(
    connected: tuple[Any, Any, Any], held_save: tuple[threading.Event, Path]
) -> None:
    repository, connection, _ = connected
    release, copy = held_save
    with warm_writer.saving_behind(repository.copies):
        with connection:
            connection.execute(sqlite.BEGIN)
            repository._entry(connection, "copy")
        assert not copy.exists()
        release.set()
    assert copy.exists()


@pytest.mark.feature("ledger-writer-copy-behind-reply")
def test_a_purge_behind_a_running_save_leaves_no_host_copy(
    connected: tuple[Any, Any, Any], held_save: tuple[threading.Event, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, connection, _ = connected
    release, copy = held_save
    monkeypatch.setattr(sqlite.outbox, "write", lambda *args: None)
    monkeypatch.setattr(repository.copies, "adopt", lambda slug, generation: None)
    host_entries.write(copy, 90, '{"older":true}')
    with warm_writer.saving_behind(repository.copies):
        with connection:
            connection.execute(sqlite.BEGIN_IMMEDIATE)
            repository.purge("copy", connection)
        assert not copy.exists()
        release.set()
    assert repository.copies.generations == {"copy": 100}
    assert not copy.exists()


@pytest.mark.feature("ledger-writer-copy-behind-reply")
def test_a_failed_save_behind_the_reply_is_logged_and_the_next_one_still_runs(
    connected: tuple[Any, Any, Any], caplog: pytest.LogCaptureFixture
) -> None:
    copies, done = connected[0].copies, threading.Event()

    def failing() -> None:
        raise ValueError("copy refused")

    with warm_writer.saving_behind(copies):
        copies.run(failing)
        copies.run(done.set)
    assert done.is_set()
    assert "copy refused" in caplog.text


@pytest.mark.feature("ledger-writer-copy-behind-reply")
def test_any_other_process_saves_its_host_copy_before_it_goes_on(connected: tuple[Any, Any, Any]) -> None:
    repository, connection, _ = connected
    with connection:
        connection.execute(sqlite.BEGIN)
        repository._entry(connection, "copy")
    assert host_entries.path(repository.copies.held, ("database", "copy")).exists()
