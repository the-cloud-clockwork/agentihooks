"""After a ledger write the page sections read again only the parts that write touched, and show what is stored."""

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import routes, task_list
from scripts.swarm_ledger.repository import refresh
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

pytestmark = pytest.mark.unit

SLUG = "kept"
SECTIONS = ("meta", "marks", "phase_status", "notes")
CONTENT = {
    "title": "Kept",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "One", "description": "d"}, {"title": "Two", "description": "d"}],
    "tasks": [{"title": f"T{number}", "phase": "p1", "lane": "eng"} for number in range(6)],
}
CHAT = {"op": "add", "id": "m1", "thread": "chat", "text": "Seen"}
RENAME = {"op": "phase_update", "id": "r1", "by": "swarm", "item": "phases/p2", "fields": {"title": "Renamed"}}
NOTE = {"op": "add", "id": "n1", "thread": "notes", "text": "Noted"}


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[SQLiteLedgerRepository, list[str]]:
    """A stored ledger as the page server reads it, and the parts each repository read asks for."""
    path = tmp_path / "ledger.sqlite3"
    SQLiteLedgerRepository(path).create(SLUG, CONTENT)
    repository = SQLiteLedgerRepository(path)
    asked: list[str] = []
    read = repository.read

    def counted(slug: str, *keys: str) -> dict[str, Any]:
        asked.extend(keys)
        return read(slug, *keys)

    monkeypatch.setattr(repository, "read", counted)
    monkeypatch.setattr(ledger_server, "repository", repository)
    monkeypatch.setattr(ledger_server, "stored", repository)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", {})
    monkeypatch.setattr(task_list, "HELD", {})
    monkeypatch.setattr(ledger_server, "doctor_holds", lambda _: ("", False))
    monkeypatch.setattr(ledger_server.core, "now_ms", lambda: 1)
    return repository, asked


def shown(repository: SQLiteLedgerRepository) -> dict[str, Any]:
    services: Any = SimpleNamespace(repository=repository)
    lists = {name: routes.collection(services, SLUG, name) for name in ("plans", "phases", "slices")}
    return {**{name: ledger_server.ledger_section(SLUG, name) for name in SECTIONS}, **lists}


def fresh(repository: SQLiteLedgerRepository, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What a page server that read nothing before shows."""
    with monkeypatch.context() as patched:
        twin = SQLiteLedgerRepository(repository.path)
        patched.setattr(ledger_server, "repository", twin)
        patched.setattr(ledger_server, "SECTIONS", {})
        patched.setattr(task_list, "HELD", {})
        return shown(twin)


@pytest.mark.feature("ledger-page-parts-kept")
def test_a_write_makes_the_sections_read_only_the_parts_it_touched(
    ledger: tuple[SQLiteLedgerRepository, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, asked = ledger
    shown(repository)
    asked.clear()
    SQLiteLedgerRepository(repository.path).apply_ops(SLUG, ops=[CHAT])
    after = shown(repository)
    assert set(asked) & {"plans", "phases", "slices", "freezes", "notes", "artifacts", "followups", "title"} == set()
    assert after == fresh(repository, monkeypatch)


@pytest.mark.feature("ledger-page-parts-kept")
@pytest.mark.parametrize(("operation", "part"), [(RENAME, "phases"), (NOTE, "notes")], ids=["phase", "note"])
def test_a_touched_part_is_read_again_and_shows_the_write(
    ledger: tuple[SQLiteLedgerRepository, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    operation: dict[str, Any],
    part: str,
) -> None:
    repository, asked = ledger
    before = shown(repository)
    asked.clear()
    SQLiteLedgerRepository(repository.path).apply_ops(SLUG, ops=[operation])
    after = shown(repository)
    assert asked.count(part) == 1
    assert after[part] != before[part]
    assert after == fresh(repository, monkeypatch)


@pytest.mark.feature("ledger-page-parts-kept")
def test_every_part_is_read_again_when_the_change_log_no_longer_tells(
    ledger: tuple[SQLiteLedgerRepository, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, asked = ledger
    shown(repository)
    asked.clear()
    SQLiteLedgerRepository(repository.path).apply_ops(SLUG, ops=[RENAME])
    monkeypatch.setattr(refresh, "changed_paths", lambda *_: None)
    after = shown(repository)
    assert {"plans", "phases", "slices", "freezes", "notes"} <= set(asked)
    assert after == fresh(repository, monkeypatch)


@pytest.mark.feature("ledger-page-parts-kept")
def test_a_slow_read_of_one_part_leaves_the_others_readable(
    ledger: tuple[SQLiteLedgerRepository, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, _ = ledger
    read = repository.read
    answered: list[dict[str, Any]] = []

    def slow(slug: str, *keys: str) -> dict[str, Any]:
        if keys == ("notes",):
            other = threading.Thread(target=lambda: answered.append(refresh.read_kept(repository, SLUG, "phases")))
            other.daemon = True
            other.start()
            other.join(10)
            assert answered
        return read(slug, *keys)

    monkeypatch.setattr(repository, "read", slow)
    refresh.read_kept(repository, SLUG, "notes")
    assert [phase["title"] for phase in answered[0]["phases"]] == ["One", "Two"]


class Stopped(BaseException):
    """Ends the keeper after one pass."""


@pytest.mark.feature("ledger-page-parts-warm")
def test_a_started_server_reads_the_parts_before_the_first_visit_without_the_message_store(
    ledger: tuple[SQLiteLedgerRepository, list[str]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    repository, asked = ledger
    waits: list[float] = []

    def stop(interval: float, timeout: float | None = None) -> None:
        waits.append(interval)
        raise Stopped

    store_reads: list[str] = []

    def holds(slug: str) -> tuple[str, bool]:
        store_reads.append(slug)
        return "", False

    with monkeypatch.context() as patched:
        patched.setattr(ledger_server, "ledger_summaries", lambda: [{"slug": "gone"}, {"slug": SLUG}])
        patched.setattr(ledger_server, "scheduled_wait", stop)
        patched.setattr(ledger_server, "doctor_holds", holds)
        patched.setattr(ledger_server, "swarm_store", lambda: store_reads.append("store"))
        with pytest.raises(Stopped):
            ledger_server.keep_parts()
    assert store_reads == []
    assert waits == [ledger_server.KEEP_S]
    assert "keep parts gone" in capsys.readouterr().err
    asked.clear()
    first = shown(repository)
    assert asked == []
    assert first == fresh(repository, monkeypatch)
