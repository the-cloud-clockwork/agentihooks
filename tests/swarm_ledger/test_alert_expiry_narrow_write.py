"""The upkeep ends the alerts past their hour on their own stored rows, never through the whole ledger."""

import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks.claim_write_rows import Counted
from scripts.swarm_ledger import api_service, request_metrics
from scripts.swarm_ledger.events.publishing import Publishing
from scripts.swarm_ledger.repository import alert_write
from scripts.swarm_ledger.repository.entry import Entry
from scripts.swarm_ledger.repository.rows import encode
from scripts.swarm_ledger.repository.sqlite import Missing, SQLiteLedgerRepository
from tests.swarm_ledger.alert_expiry_cases import CASES, QUIET, assert_same_expiry
from tests.swarm_ledger.narrow_write_cases import HOUR_MS, TABLES, created, rows_of, sync_alert
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large

SLUG = "upkept"


def aged(repository: Any, slug: str) -> None:
    document: dict[str, Any] = repository.export_document(slug)
    document["alerts"] = [sync_alert("tasks/t3", repository.domain.now_ms() - HOUR_MS)]
    repository.import_document(slug, document, replace=True)


def store(folder: Path) -> Any:
    return SQLiteLedgerRepository(folder / "ledger.sqlite3")


def old(folder: Path) -> Any:
    repository = store(folder)
    created(repository, SLUG, None)
    aged(repository, SLUG)
    return store(folder)


def upkept(monkeypatch: pytest.MonkeyPatch, repository: Any, slug: str) -> None:
    server: Any = api_service.server
    monkeypatch.setattr(server, "repository", Publishing(repository))
    monkeypatch.setattr(server, "ledger_summaries", lambda: [{"slug": slug}])


def closings(repository: Any, slug: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = repository.read(slug, "_meta.events")["_meta"]["events"]
    return [event for event in events if event["kind"] == "alert closed"]


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_a_pass_over_a_large_ledger_with_one_old_alert_never_asks_for_the_whole_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aged(large(tmp_path), LARGE)
    served: Any = SQLiteLedgerRepository(tmp_path / "large.sqlite3")
    upkept(monkeypatch, served, LARGE)

    def whole(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the alert expiry asked for the whole ledger")

    with monkeypatch.context() as patch:
        for name in ("current", "get_document", "export_document", "apply_ops", "_entry"):
            patch.setattr(SQLiteLedgerRepository, name, whole)
        patch.setattr(Entry, "for_write", whole)
        api_service.expire_alerts()
    assert served.generations() == {}
    [alert] = served.read(LARGE, "alerts")["alerts"]
    assert (alert["state"], alert["closed_by"], alert["outcome"]) == ("done", "swarm", QUIET)
    [closing] = closings(served, LARGE)
    assert (closing["by"], closing["target"], closing["text"]) == ("swarm", "alerts/al-0-0", QUIET)
    assert closing["rev"] == served.read(LARGE, "_meta.rev")["_meta"]["rev"]


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
@pytest.mark.parametrize("case", sorted(CASES))
def test_a_narrow_expiry_stores_what_the_whole_write_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    assert_same_expiry(lambda name: store(tmp_path / name), case, monkeypatch)


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_an_alert_another_server_ended_before_the_lock_is_not_ended_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = old(tmp_path), store(tmp_path)
    locked: Any = request_metrics.locked
    after: list[dict[str, Any]] = []

    def late(lock: Any) -> Any:
        monkeypatch.setattr(request_metrics, "locked", locked)
        assert first.expire_alerts(SLUG) is True
        after.append(rows_of(first, SLUG))
        return locked(lock)

    monkeypatch.setattr(request_metrics, "locked", late)
    assert second.expire_alerts(SLUG) is True
    assert after == [rows_of(second, SLUG)]
    assert len(closings(second, SLUG)) == 1


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_a_refused_lock_leaves_the_alert_to_the_next_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = old(tmp_path)
    upkept(monkeypatch, repository, SLUG)

    def refused(*args: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(request_metrics, "begin_ledger", refused)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            api_service.expire_alerts()
    assert closings(repository, SLUG) == []
    api_service.expire_alerts()
    assert len(closings(repository, SLUG)) == 1


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_a_ledger_missing_a_part_the_whole_write_creates_takes_the_whole_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = old(tmp_path)
    with repository.connect() as connection, connection:
        for table in TABLES:
            connection.execute(f"DELETE FROM {table} WHERE slug=? AND path=?", (SLUG, encode(["notifications"])))
    before = rows_of(repository, SLUG)
    assert repository.expire_alerts(SLUG) is False
    assert rows_of(repository, SLUG) == before
    upkept(monkeypatch, repository, SLUG)
    api_service.expire_alerts()
    assert len(closings(repository, SLUG)) == 1
    assert repository.read(SLUG, "notifications")["notifications"] == []


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_an_expiry_on_a_missing_ledger_names_it(tmp_path: Path) -> None:
    with pytest.raises(Missing, match="absent"):
        old(tmp_path).expire_alerts("absent")


def fetched(folder: Path, tasks: int) -> int:
    folder.mkdir()
    aged(large(folder, tasks=tasks), LARGE)
    repository: Any = SQLiteLedgerRepository(folder / "large.sqlite3")
    with repository.connect() as connection, connection:
        counted = Counted(connection)
        assert alert_write.expire(repository, counted, LARGE) is True
    assert len(closings(repository, LARGE)) == 1
    return counted.fetched


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
def test_an_expiry_fetches_no_more_rows_for_more_tasks(tmp_path: Path) -> None:
    assert fetched(tmp_path / "many", 60) == fetched(tmp_path / "few", 2)


@pytest.mark.feature("ledger-alert-expiry-narrow-write")
@pytest.mark.parametrize(("published", "ended", "reads"), [(True, True, 1), (False, True, 0), (True, False, 0)])
def test_an_expiry_publishes_only_a_published_ledger_it_wrote(published: bool, ended: bool, reads: int) -> None:
    seen: list[tuple[str, str]] = []

    def current(slug: str) -> Any:
        seen.append((threading.current_thread().name, slug))
        return SimpleNamespace(generation=-1)

    wrapper: Any = Publishing(SimpleNamespace(expire_alerts=lambda slug: ended, current=current))
    if published:
        wrapper.published["demo"] = 0
    assert wrapper.expire_alerts("demo") is ended
    wrapper.drain(5)
    assert seen == [("ledger-publish", "demo")] * reads
