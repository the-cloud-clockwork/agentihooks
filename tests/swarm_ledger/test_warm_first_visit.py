"""A started page server has read what a first page visit would otherwise wait for."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.events.publishing import Publishing
from scripts.swarm_ledger.repository import refresh, sqlite
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository

pytestmark = pytest.mark.unit

SLUG = "warm"
CONTENT = {
    "title": "Warm",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "One", "description": "d"}],
    "tasks": [{"title": f"T{number}", "phase": "p1", "lane": "eng"} for number in range(3)],
}


class Stopped(BaseException):
    """Ends a loop after one pass."""


def one_pass(monkeypatch: pytest.MonkeyPatch, loop: Callable[[], None], slugs: list[str]) -> list[float]:
    waits: list[float] = []

    def stop(interval: float, timeout: float | None = None) -> None:
        waits.append(interval)
        raise Stopped

    with monkeypatch.context() as patched:
        patched.setattr(ledger_server, "ledger_summaries", lambda: [{"slug": slug} for slug in slugs])
        patched.setattr(ledger_server, "scheduled_wait", stop)
        with pytest.raises(Stopped):
            loop()
    return waits


@pytest.mark.feature("ledger-first-visit-warm")
def test_a_visit_after_the_first_pass_starts_no_whole_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "ledger.sqlite3"
    SQLiteLedgerRepository(path).create(SLUG, CONTENT)
    stored = SQLiteLedgerRepository(path)
    repository = Publishing(stored)
    loads: list[str] = []
    load: Any = sqlite.load

    def counted(connection: Any, slug: str) -> Any:
        loads.append(slug)
        return load(connection, slug)

    monkeypatch.setattr(sqlite, "load", counted)
    monkeypatch.setattr(ledger_server, "stored", stored)
    monkeypatch.setattr(ledger_server, "repository", repository)
    monkeypatch.setattr(ledger_server, "SECTIONS", {})
    monkeypatch.setattr(ledger_server, "SUMMARY_BUILDS", {})
    one_pass(monkeypatch, ledger_server.keep_parts, [SLUG])
    assert loads == [SLUG]
    assert repository.pending == repository.published == {}
    assert repository.current(SLUG).state["title"] == "Warm"
    assert loads == [SLUG]


FIRST = ("hives", "marks", "orders", "lifecycle")


@pytest.mark.feature("ledger-first-visit-warm")
def test_the_commands_of_the_newest_ledgers_are_read_before_a_visit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, str]] = []

    def part(slug: str, name: str) -> dict[str, Any]:
        asked.append((slug, name))
        if slug == "silent":
            raise OSError("no answer")
        return {name: []}

    monkeypatch.setattr(ledger_server, "swarm_part", part)
    monkeypatch.setattr(ledger_server, "first_answers", lambda _: {})
    slugs = ["silent", *(f"s{number}" for number in range(refresh.LEDGERS_KEPT))]
    waits = one_pass(monkeypatch, ledger_server.keep_answers, slugs)
    assert asked == [(slug, "commands") for slug in slugs[: refresh.LEDGERS_KEPT]]
    assert waits == [ledger_server.KEEP_S]
    assert "keep commands silent: no answer" in capsys.readouterr().err


@pytest.mark.feature("ledger-first-visit-warm")
def test_each_first_answer_is_read_once_and_again_only_after_it_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def answer(name: str) -> Callable[[], None]:
        def read() -> None:
            asked.append(name)
            if name == "orders" and asked.count(name) == 1:
                raise OSError("no answer")

        return read

    def passes(interval: float, timeout: float | None = None) -> None:
        asked.append("pass")
        if asked.count("pass") == 3:
            raise Stopped

    monkeypatch.setattr(ledger_server, "ledger_summaries", lambda: [{"slug": SLUG}])
    monkeypatch.setattr(ledger_server, "scheduled_wait", passes)
    monkeypatch.setattr(ledger_server, "swarm_part", lambda _, name: asked.append(name))
    monkeypatch.setattr(ledger_server, "first_answers", lambda _: {name: answer(name) for name in FIRST})
    with pytest.raises(Stopped):
        ledger_server.keep_answers()
    assert asked == [*FIRST, "commands", "pass", "orders", "commands", "pass", "commands", "pass"]
    assert f"keep orders {SLUG}: no answer" in capsys.readouterr().err


@pytest.mark.feature("ledger-first-visit-warm")
def test_the_first_answers_are_those_a_page_asks_and_publish_no_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_ledger import ports
    from scripts.swarm_ledger.api import hives, routes

    path = tmp_path / "ledger.sqlite3"
    SQLiteLedgerRepository(path).create(SLUG, CONTENT)
    stored = SQLiteLedgerRepository(path)
    repository = Publishing(stored)
    seen: list[Any] = []

    def judged(state: dict[str, Any], fix: str, slug: str) -> None:
        seen.append((state["title"], fix, slug))

    monkeypatch.setattr(ledger_server, "stored", stored)
    monkeypatch.setattr(ledger_server, "repository", repository)
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: "store")
    monkeypatch.setattr(ledger_server, "ledger_section", lambda slug, name: seen.append((slug, name)))
    monkeypatch.setattr(ledger_server, "swarm_part", lambda slug, name: seen.append((slug, name)))
    monkeypatch.setattr(hives, "view", lambda store, now_ms: seen.append((store, now_ms > 0)))
    monkeypatch.setattr(routes, "fix_phase", lambda services, slug: "p-fix")
    monkeypatch.setattr(ports.swarm().order_check, "read", judged)
    answers = ledger_server.first_answers(SLUG)
    assert tuple(answers) == FIRST
    for read in answers.values():
        read()
    assert seen == [("store", True), (SLUG, "marks"), ("Warm", "p-fix", SLUG), (SLUG, "lifecycle")]
    assert repository.pending == repository.published == {}


@pytest.mark.feature("ledger-first-visit-warm")
def test_the_fresh_check_fails_once_a_server_leaves_a_first_read_to_the_visit(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import ledger_first_visit
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["ledger-first-visit-warm"] is ledger_first_visit.read_ahead
    assert ledger_first_visit.read_ahead()
    for name, broken in (
        ("keep_parts", lambda: None),
        ("keep_answers", lambda: None),
        ("first_answers", lambda _: {}),
        ("SWITCH_INTERVAL_S", 0.005),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(ledger_server, name, broken)
            assert not ledger_first_visit.read_ahead()
