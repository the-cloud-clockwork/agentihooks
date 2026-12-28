import importlib
import json
import re
import threading
from collections.abc import Iterable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm_ledger import ledger_clock, ledger_life
from scripts.swarm_ledger import ledger_server as server
from scripts.swarm_ledger.repository import artifact_files, bin_storage, media_files, outbox, postgres
from scripts.swarm_ledger.storage import default as default_repository

core: Any = importlib.import_module("scripts.swarm_ledger.ledger_core")
repository: Any = default_repository()
HOUR = 60 * 60 * 1000
DAY = 24 * HOUR
T0 = 1_800_000_000_000
CONTENT = {
    "title": "Work",
    "overview": "o",
    "sources": [],
    "phases": [{"title": "look", "description": "d"}],
    "tasks": [
        {
            "title": "first",
            "phase": "p1",
            "lane": "eng",
            "description": "Store the admitted agent claim in the same transaction as its task revision and outbox event, "
            "keep the current task fields and let the relay publish each committed revision once after the write "
            "succeeds. Done when the stored claim names the admitted agent and the outbox identifies that task.",
        }
    ],
    "questions": [],
    "followups": [],
}


class Host:
    """The swarms a clock turn reads and stops."""

    def __init__(self, **states: str) -> None:
        self.states: dict[str, str | None] = {**states}
        self.unread: set[str] = set()
        self.stopped: list[tuple[str, str]] = []
        self.refusal = ""

    def read(self, slugs: Iterable[str]) -> dict[str, str | None]:
        return {slug: self.states.get(slug) for slug in slugs if slug not in self.unread}

    def stop(self, slug: str) -> str:
        self.stopped.append((slug, where(slug)))
        return self.refusal


def where(slug: str) -> str:
    return bin_storage.marks().where(slug)


def made(slug: str, at: int = T0, size: str = "swarm") -> str:
    with patch.object(core, "now_ms", return_value=at):
        assert repository.create(slug, CONTENT, size)
    return slug


def turn(host: Host, now: int) -> list[tuple[str, str, str]]:
    return [(move.slug, move.source, move.target) for move in ledger_clock.turn(host.read, host.stop, now)]


@pytest.fixture(autouse=True)
def began() -> Iterator[None]:
    with repository.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for (slug,) in connection.execute("SELECT slug FROM ledgers").fetchall():
            repository.purge(slug, connection)
        for name in (*bin_storage.PER_SLUG, bin_storage.CLOCK):
            repository.save_registry(connection, name, {})
    assert bin_storage.begin(T0)
    yield


@pytest.mark.feature("ledger-life-table")
@pytest.mark.parametrize("state", [None, "running", "drained", "paused", "stopping", "stopped"])
def test_without_the_check_a_ledger_leaves_home_after_eight_hours(state: str | None) -> None:
    made("test-run")
    host = Host(**({"test-run": state} if state else {}))
    assert turn(host, T0) == []
    assert turn(host, T0 + 8 * HOUR - 1) == []
    assert where("test-run") == "home"
    assert turn(host, T0 + 8 * HOUR) == [("test-run", "home", "archive")]
    assert bin_storage.marks().archive == {"test-run": T0 + 8 * HOUR}


@pytest.mark.feature("ledger-life-table")
@pytest.mark.parametrize("state", ["running", "drained"])
def test_with_the_check_a_working_ledger_stays_on_home(state: str) -> None:
    made("works")
    bin_storage.set_active("works", True, "operator", now=T0)
    assert turn(Host(works=state), T0 + 400 * DAY) == []
    assert where("works") == "home"


@pytest.mark.feature("ledger-life-table")
@pytest.mark.parametrize("state", ["paused", "stopping", "stopped"])
def test_with_the_check_a_ledger_paused_for_thirty_days_goes_to_the_archive(state: str) -> None:
    made("rests")
    bin_storage.set_active("rests", True, "operator", now=T0)
    host = Host(rests=state)
    since = T0 + 3 * DAY
    assert turn(host, since) == []
    assert bin_storage.marks().paused == {"rests": since}
    assert turn(host, since + 30 * DAY - 1) == []
    assert turn(host, since + 30 * DAY) == [("rests", "home", "archive")]
    assert bin_storage.marks().paused == {}


@pytest.mark.feature("ledger-life-table")
def test_a_closed_ledger_with_the_check_counts_as_paused_while_its_swarm_still_runs() -> None:
    made("closed-one")
    bin_storage.set_active("closed-one", True, "operator", now=T0)
    with patch.object(core, "now_ms", return_value=T0 + DAY):
        repository.apply_ops("closed-one", ops=[{"op": "close", "id": "c1", "by": "swarm"}])
    host = Host(**{"closed-one": "running"})
    assert turn(host, T0 + DAY) == []
    assert turn(host, T0 + 31 * DAY) == [("closed-one", "home", "archive")]


@pytest.mark.feature("ledger-life-table")
def test_a_swarm_that_works_in_between_starts_its_thirty_days_again() -> None:
    made("breaks")
    bin_storage.set_active("breaks", True, "operator", now=T0)
    host = Host(breaks="paused")
    turn(host, T0)
    host.states["breaks"] = "running"
    assert turn(host, T0 + 29 * DAY) == []
    assert bin_storage.marks().paused == {}
    host.states["breaks"] = "paused"
    assert turn(host, T0 + 29 * DAY + HOUR) == []
    assert turn(host, T0 + 58 * DAY) == []
    assert turn(host, T0 + 59 * DAY + HOUR) == [("breaks", "home", "archive")]


@pytest.mark.feature("ledger-life-table")
def test_a_ledger_without_a_swarm_works_when_it_is_changed() -> None:
    made("small-one", size="small")
    bin_storage.set_active("small-one", True, "operator", now=T0)
    with patch.object(core, "now_ms", return_value=T0 + 20 * DAY):
        repository.apply_ops("small-one", ops=[{"op": "add", "thread": "chat", "id": "c1", "text": "still here"}])
    assert turn(Host(), T0 + 50 * DAY - 1) == []
    assert turn(Host(), T0 + 50 * DAY) == [("small-one", "home", "archive")]


@pytest.mark.feature("ledger-life-table")
def test_the_archive_keeps_a_ledger_seven_days_and_one_with_the_check_for_ever() -> None:
    for slug in ("goes", "stays"):
        made(slug)
        bin_storage.archive(slug, now=T0)
    bin_storage.set_active("stays", True, "operator", now=T0)
    assert turn(Host(), T0 + 7 * DAY - 1) == []
    assert turn(Host(), T0 + 7 * DAY) == [("goes", "archive", "trash")]
    assert bin_storage.entries() == {"goes": T0 + 7 * DAY}
    assert turn(Host(), T0 + 36 * DAY) == []
    assert where("stays") == "archive"


@pytest.mark.feature("ledger-life-table")
@pytest.mark.parametrize("checked", [False, True])
def test_the_trash_deletes_a_ledger_after_thirty_days(checked: bool) -> None:
    made("thrown")
    if checked:
        bin_storage.set_active("thrown", True, "operator", now=T0)
    bin_storage.delete("thrown", now=T0)
    assert turn(Host(), T0 + 30 * DAY) == []
    assert repository.exists("thrown")
    assert turn(Host(), T0 + 30 * DAY + 1) == [("thrown", "trash", "deleted")]
    assert not repository.exists("thrown")


@pytest.mark.feature("ledger-life-restore")
@pytest.mark.parametrize("checked", [False, True])
@pytest.mark.parametrize("leave", [bin_storage.archive, bin_storage.delete])
def test_a_restored_ledger_has_eight_hours_again_and_keeps_its_check(leave: Any, checked: bool) -> None:
    made("back")
    if checked:
        bin_storage.set_active("back", True, "operator", now=T0)
    leave("back", now=T0)
    assert bin_storage.restore("back", now=T0 + 6 * DAY) is True
    assert bin_storage.restore("back", now=T0 + 6 * DAY) is False
    assert where("back") == "home"
    assert ("back" in bin_storage.marks().active) is checked
    host = Host(back="running")
    assert turn(host, T0 + 6 * DAY + 8 * HOUR - 1) == []
    assert turn(host, T0 + 6 * DAY + 8 * HOUR) == ([] if checked else [("back", "home", "archive")])


@pytest.mark.feature("ledger-life-restore")
def test_a_restored_ledger_whose_swarm_still_stands_still_gets_thirty_days_again() -> None:
    made("rests")
    bin_storage.set_active("rests", True, "operator", now=T0)
    host = Host(rests="stopped")
    turn(host, T0)
    assert turn(host, T0 + 30 * DAY) == [("rests", "home", "archive")]
    bin_storage.restore("rests", now=T0 + 90 * DAY)
    assert turn(host, T0 + 90 * DAY) == []
    assert turn(host, T0 + 120 * DAY - 1) == []
    assert turn(host, T0 + 120 * DAY) == [("rests", "home", "archive")]


@pytest.mark.feature("ledger-life-cleared-check")
def test_clearing_the_check_on_home_gives_eight_hours_from_that_moment() -> None:
    made("cleared")
    bin_storage.set_active("cleared", True, "operator", now=T0)
    host = Host(cleared="running")
    bin_storage.set_active("cleared", False, "operator", now=T0 + 20 * DAY)
    assert turn(host, T0 + 20 * DAY) == []
    assert turn(host, T0 + 20 * DAY + 8 * HOUR - 1) == []
    assert host.stopped == []
    assert turn(host, T0 + 20 * DAY + 8 * HOUR) == [("cleared", "home", "archive")]


@pytest.mark.feature("ledger-life-cleared-check")
def test_clearing_the_check_in_the_archive_gives_seven_days_from_that_moment() -> None:
    made("cleared")
    bin_storage.set_active("cleared", True, "operator", now=T0)
    bin_storage.archive("cleared", now=T0)
    bin_storage.set_active("cleared", False, "operator", now=T0 + 90 * DAY)
    [row] = repository.summaries()
    assert ledger_life.in_archive(row, bin_storage.marks()) == {
        "active": False,
        "archived_at": T0,
        "leaves_at": T0 + 97 * DAY,
    }
    assert turn(Host(), T0 + 97 * DAY - 1) == []
    assert turn(Host(), T0 + 97 * DAY) == [("cleared", "archive", "trash")]


@pytest.mark.feature("ledger-life-cleared-check")
def test_clearing_a_check_nobody_set_gives_no_time() -> None:
    made("bare")
    bin_storage.set_active("bare", False, "operator", now=T0 + 7 * HOUR)
    assert turn(Host(), T0 + 8 * HOUR) == [("bare", "home", "archive")]


@pytest.mark.feature("ledger-life-stops-swarm")
def test_a_swarm_running_at_eight_hours_is_stopped_before_its_ledger_leaves(capsys: pytest.CaptureFixture[str]) -> None:
    for slug in ("runs", "stands", "bare"):
        made(slug)
    host = Host(runs="running", stands="stopped")
    moved = turn(host, T0 + 8 * HOUR)
    assert sorted(moved) == [(slug, "home", "archive") for slug in ("bare", "runs", "stands")]
    assert host.stopped == [("runs", "home")]
    assert sorted(capsys.readouterr().err.splitlines()[-3:]) == [
        f"ledger {slug} from home to archive: 8 hours without the active check" for slug in ("bare", "runs", "stands")
    ]


@pytest.mark.feature("ledger-life-stops-swarm")
def test_a_ledger_whose_swarm_cannot_be_stopped_or_read_stays_and_is_tried_again(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for slug in ("runs", "unread"):
        made(slug)
    host = Host(runs="running", unread="running")
    host.refusal, host.unread = "no controller", {"unread"}
    assert turn(host, T0 + 8 * HOUR) == []
    assert "ledger runs not archived, stop failed: no controller\n" in capsys.readouterr().err
    host.refusal, host.unread = "", set()
    assert sorted(turn(host, T0 + 9 * HOUR)) == [("runs", "home", "archive"), ("unread", "home", "archive")]


@pytest.mark.feature("ledger-life-first-run")
def test_ledgers_older_than_the_clock_count_from_its_first_turn(capsys: pytest.CaptureFixture[str]) -> None:
    for slug in ("old-one", "rig-grade-swarm"):
        made(slug, at=T0 - 100 * DAY)
    with repository.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        repository.save_registry(connection, bin_storage.CLOCK, {})
    host = Host(**{"old-one": "running", "rig-grade-swarm": "running"})
    assert turn(host, T0) == []
    assert capsys.readouterr().err == f"ledger clock began at {T0}, active: rig-grade-swarm\n"
    assert turn(host, T0 + 8 * HOUR - 1) == []
    assert turn(host, T0 + 8 * HOUR) == [("old-one", "home", "archive")]
    assert where("rig-grade-swarm") == "home"


@pytest.mark.feature("ledger-life-first-run")
def test_an_old_stored_summary_without_created_time_keeps_home_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    slug = made("old-summary", at=T0 - 100 * DAY)
    with repository.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        summary = json.loads(connection.execute("SELECT summary FROM ledgers WHERE slug=?", (slug,)).fetchone()[0])
        del summary["created_at"]
        connection.execute("UPDATE ledgers SET summary=? WHERE slug=?", (json.dumps(summary), slug))
    monkeypatch.setattr(server, "swarm_state", lambda name: None)
    row = server.home_summaries()[0]
    assert row["slug"] == slug
    assert row["created_at"] is None
    assert row["leaves_at"] == T0 + 8 * HOUR
    assert turn(Host(), T0 + 8 * HOUR) == [(slug, "home", "archive")]


@pytest.mark.feature("ledger-life-first-run")
def test_the_first_turn_gives_the_check_once() -> None:
    made("rig-grade-swarm")
    assert bin_storage.begin(T0 + 1) is False
    assert bin_storage.marks().active == {}


@pytest.mark.feature("ledger-life-one-clock")
def test_two_services_turn_the_clock_at_once_and_one_does_the_work(capsys: pytest.CaptureFixture[str]) -> None:
    made("runs")
    host, together = Host(runs="running"), threading.Barrier(2, timeout=20)
    moved: list[list[ledger_life.Move]] = []

    def read(slugs: Iterable[str]) -> dict[str, str | None]:
        found = host.read(slugs)
        together.wait()
        return found

    def service() -> None:
        moved.append(ledger_clock.turn(read, host.stop, T0 + 8 * HOUR))

    threads = [threading.Thread(target=service) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(len(moves) for moves in moved) == [0, 1]
    assert host.stopped == [("runs", "home")]
    assert capsys.readouterr().err.count("ledger runs from home to archive") == 1


@pytest.mark.feature("ledger-life-one-clock")
def test_the_clock_of_a_shared_store_reads_the_time_of_the_database() -> None:
    asked: list[str] = []

    class Connection:
        def execute(self, sql: str) -> "Connection":
            asked.append(sql)
            return self

        def fetchone(self) -> tuple[int]:
            return (T0,)

    shared: Any = postgres.PostgresLedgerRepository("postgresql://nowhere")
    assert shared.now(Connection()) == T0
    assert asked == [postgres.DATABASE_TIME]


@pytest.mark.feature("ledger-life-one-clock")
def test_a_turn_that_ended_part_way_is_done_by_the_next_one() -> None:
    made("runs")
    assert bin_storage.claim(T0 + 8 * HOUR) is True
    assert turn(Host(), T0 + 8 * HOUR + bin_storage.TURN_MS - 1) == []
    assert turn(Host(), T0 + 8 * HOUR + bin_storage.TURN_MS) == [("runs", "home", "archive")]


def test_a_turn_without_a_given_time_takes_the_stores_own() -> None:
    made("runs")
    with patch.object(core, "now_ms", return_value=T0 + 8 * HOUR):
        assert ledger_clock.turn(Host().read, Host().stop) == [
            ledger_life.Move("runs", "home", "archive", ledger_life.UNCHECKED)
        ]
        bin_storage.restore("runs")
        assert bin_storage.marks().fresh == {"runs": T0 + 8 * HOUR}


@pytest.mark.feature("ledger-life-deletion")
def test_final_deletion_leaves_no_row_of_the_ledger_in_any_table() -> None:
    slug = made("gone-for-good")
    made("kept")
    repository.apply_ops(
        slug,
        ops=[
            {"op": "join", "id": "j1", "by": "w"},
            {"op": "add", "thread": "tasks/t1/comments", "id": "c1", "by": "w", "text": "a comment"},
        ],
    )
    artifact_files.save(slug, "a.md", b"artifact")
    media_files.save(slug, "m.png", b"image", T0)
    repository.hold_revision("relay", slug, 1)
    bin_storage.set_active(slug, True, "operator", now=T0)
    bin_storage.archive(slug, now=T0)
    bin_storage.restore(slug, now=T0)
    turn(Host(**{slug: "paused"}), T0)
    bin_storage.delete(slug, now=T0)
    assert held(slug) >= {"ledgers", "fields", "resources", "threads", "events", "artifact_files", "media_files"}
    assert held(slug) >= {"registry", "relay_journal", "work_nodes", "outbox"}
    assert (slug, "trash", "deleted") in turn(Host(kept="running"), T0 + 30 * DAY + 1)
    assert held(slug) == {"outbox"}
    outbox.relay(repository, Taken(), batch=1000, clock=lambda: T0)
    outbox.prune(repository, 0, clock=lambda: T0 + 1)
    assert held(slug) == set()
    assert "ledgers" in held("kept")


class Taken:
    def publish(self, subject: str, event: object) -> object:
        return True


def held(slug: str) -> set[str]:
    with repository.connect() as connection:
        tables = [name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {
            table
            for table in tables
            if any(slug in str(cell) for row in connection.execute(f"SELECT * FROM {table}") for cell in row)
        }


@pytest.mark.feature("ledger-life-deletion")
def test_many_expired_ledgers_go_in_short_transactions_and_the_operators_words_go_after_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.context import operator_words

    asked: list[tuple[int, int]] = []
    locks: list[str] = []
    monkeypatch.setattr(
        operator_words, "forget", lambda *swarms: asked.append((len(swarms), len(bin_storage.entries())))
    )
    slugs = [f"old-{number:02}" for number in range(25)]
    for slug in slugs:
        bin_storage.delete(slug, now=T0)
    monkeypatch.setattr(repository, "trace", lambda text: locks.append(text) if text == "BEGIN IMMEDIATE" else None)
    assert bin_storage.purge_expired(now=T0 + 30 * DAY + 1) == slugs
    assert asked == [(10, 15), (10, 5), (5, 0)]
    assert len(locks) == 3


@pytest.mark.feature("ledger-life-deletion")
def test_a_deletion_that_fails_keeps_the_operators_words(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import operator_words

    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(operator_words, "forget", lambda *swarms: asked.append(swarms))
    made("stuck")
    bin_storage.delete("stuck", now=T0)

    def refuse(slug: str, connection: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(repository, "purge", refuse)
    with pytest.raises(OSError, match="disk full"):
        bin_storage.purge_expired(now=T0 + 30 * DAY + 1)
    assert asked == []
    assert bin_storage.entries() == {"stuck": T0}


@pytest.mark.feature("ledger-life-arrival")
def test_an_imported_ledger_counts_from_its_arrival() -> None:
    document = repository.export_document(made("old-one", at=T0 - 100 * DAY))
    with repository.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        repository.purge("old-one", connection)
    with patch.object(core, "now_ms", return_value=T0 + 50 * DAY):
        repository.import_document("old-one", document)
    host = Host(**{"old-one": "running"})
    [row] = repository.summaries()
    assert (row["created_at"], row["arrived_at"]) == (T0 - 100 * DAY, T0 + 50 * DAY)
    assert turn(host, T0 + 50 * DAY + 8 * HOUR - 1) == []
    assert host.stopped == []
    assert turn(host, T0 + 50 * DAY + 8 * HOUR) == [("old-one", "home", "archive")]


@pytest.mark.feature("ledger-life-arrival")
def test_a_ledger_that_arrives_with_an_old_archive_mark_gets_seven_days() -> None:
    made("moved", at=T0 + 50 * DAY)
    bin_storage.archive("moved", now=T0)
    assert turn(Host(), T0 + 57 * DAY - 1) == []
    assert turn(Host(), T0 + 57 * DAY) == [("moved", "archive", "trash")]


def test_an_active_mark_counts_whatever_its_value_and_is_cleared() -> None:
    made("marked")
    with repository.connect() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        repository.save_registry(connection, "active", {"marked": None})
    assert turn(Host(marked="running"), T0 + 9 * HOUR) == []
    bin_storage.set_active("marked", False, "operator", now=T0 + 9 * HOUR)
    assert bin_storage.marks().active == {}
    assert bin_storage.marks().fresh == {"marked": T0 + 9 * HOUR}


@pytest.mark.feature("ledger-life-lists")
def test_each_list_names_the_check_and_when_a_ledger_moves_next(monkeypatch: pytest.MonkeyPatch) -> None:
    states = {"runs": "running", "rests": "paused"}
    monkeypatch.setattr(server, "swarm_state", states.get)
    for slug in ("runs", "rests", "test-run", "archived", "kept", "thrown"):
        made(slug)
    for slug in ("runs", "rests", "kept"):
        bin_storage.set_active(slug, True, "operator", now=T0)
    for slug, at in (("archived", T0 + 1), ("kept", T0 + 2)):
        bin_storage.archive(slug, now=at)
    bin_storage.delete("thrown", now=T0)
    turn(Host(**states), T0 + HOUR)

    home = {row["slug"]: row for row in server.home_summaries()}
    fields = ("active", "created_at", "leaves_at", "paused_at", "swarm")
    assert {slug: tuple(row[field] for field in fields) for slug, row in home.items()} == {
        "runs": (True, T0, None, None, "running"),
        "rests": (True, T0, T0 + HOUR + 30 * DAY, T0 + HOUR, "paused"),
        "test-run": (False, T0, T0 + 8 * HOUR, None, None),
    }
    assert [
        (row["slug"], row["active"], row["archived_at"], row["leaves_at"]) for row in server.archive_summaries()
    ] == [
        ("kept", True, T0 + 2, None),
        ("archived", False, T0 + 1, T0 + 1 + 7 * DAY),
    ]
    assert [(row["slug"], row["active"], row["days_left"]) for row in server.bin_summaries(now=T0)] == [
        ("thrown", False, 30)
    ]


@pytest.mark.feature("ledger-life-lists")
def test_one_ledger_tells_where_it_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "swarm_state", lambda slug: "running")
    made("one")
    shared = {"active": False, "created_at": T0, "archived_at": None, "paused_at": None}
    assert server.life_of("one") == {**shared, "where": "home", "leaves_at": T0 + 8 * HOUR}
    bin_storage.archive("one", now=T0 + 1)
    archived = {"where": "archive", "archived_at": T0 + 1, "leaves_at": T0 + 1 + 7 * DAY}
    assert server.life_of("one") == {**shared, **archived}
    bin_storage.delete("one", now=T0 + 2)
    assert server.life_of("one") == {**shared, "where": "trash", "leaves_at": T0 + 2 + 30 * DAY}


@pytest.mark.feature("ledger-life-lists")
def test_before_the_first_turn_no_ledger_has_a_time_to_leave() -> None:
    marks = ledger_life.Marks({}, {}, {}, {}, {}, None)
    assert ledger_life.leaves_home({"slug": "one", "created_at": T0, "updated_at": T0}, marks, None) is None


def test_a_person_moves_a_ledger_once_and_each_move_is_logged(capsys: pytest.CaptureFixture[str]) -> None:
    made("moved")
    capsys.readouterr()
    assert bin_storage.archive("moved", now=T0) is True
    assert bin_storage.archive("moved", now=T0 + 1) is False
    bin_storage.delete("moved", now=T0 + 2)
    bin_storage.delete("moved", now=T0 + 3)
    assert bin_storage.archive("moved", now=T0 + 4) is False
    assert bin_storage.entries() == {"moved": T0 + 2}
    bin_storage.restore("moved", now=T0 + 5)
    bin_storage.set_active("moved", True, "master@a1b2c3-0001", now=T0)
    bin_storage.set_active("moved", False, "operator")
    assert capsys.readouterr().err.splitlines() == [
        "ledger moved from home to archive: asked for",
        "ledger moved from archive to trash: asked for",
        "ledger moved from trash to home: asked for",
        "ledger moved active on by master@a1b2c3-0001",
        "ledger moved active off by operator",
    ]


def test_every_way_out_of_home_is_in_the_text_of_the_move() -> None:
    texts = (ledger_life.UNCHECKED, ledger_life.PAUSED, ledger_life.KEPT, ledger_life.EXPIRED)
    assert [re.findall(r"\d+", text) for text in texts] == [["8"], ["30"], ["7"], ["30"]]
