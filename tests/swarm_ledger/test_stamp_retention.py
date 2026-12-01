"""Writes drop the stamps of items closed over a week ago and keep every other stamp."""

from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import sqlite, stamp_retention
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.test_repository_outbox import CONTENT

NOW = 1_800_000_000_000
DAY = 86_400_000
CHAT = {"op": "add", "id": "m1", "thread": "chat", "text": "hello"}


def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[int]) -> SQLiteLedgerRepository:
    repo = SQLiteLedgerRepository(tmp_path / "ledgers" / sqlite.DATABASE)
    monkeypatch.setattr(repo.domain, "now_ms", lambda: clock[0])
    repo.create("ledger", CONTENT, "swarm")
    return repo


def stamps(repo: SQLiteLedgerRepository) -> dict[str, Any]:
    return repo.read("ledger", "_meta.stamps")["_meta"].get("stamps", {})


def close(repo: SQLiteLedgerRepository, task_id: str) -> None:
    repo.apply_ops("ledger", changes=[{"path": f"tasks/{task_id}/done", "value": True}])


@pytest.mark.feature("ledger-stamp-retention")
def test_a_write_drops_the_stamps_of_items_closed_over_a_week_ago(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [NOW - 8 * DAY]
    repo = ledger(tmp_path, monkeypatch, clock)
    close(repo, "t1")
    clock[0] = NOW - DAY
    close(repo, "t2")
    assert {"tasks/t1/done", "tasks/t2/done"} <= set(stamps(repo))
    clock[0] = NOW
    repo.apply_ops("ledger", ops=[CHAT])
    kept = stamps(repo)
    assert "tasks/t1/done" not in kept
    assert {"tasks/t2/done", "chat"} <= set(kept)


def stamp(at: int) -> dict[str, Any]:
    return {"at": at, "rev": 1, "by": "eng"}


def doc() -> dict[str, Any]:
    return {
        "tasks": [
            {"id": "t-done", "done": True},
            {"id": "t-finished", "state": "done"},
            {"id": "t-out", "out_of_scope": True},
            {"id": "t-open", "state": "open"},
            {"id": "t-recent", "done": True},
        ],
        "followups": [{"id": "f-done", "done": True}],
        "phases": [{"id": "p-done", "done": True}],
        "questions": [{"id": "q-out", "out_of_scope": True}],
        "notes": [{"id": "n-done", "done": True}],
    }


def old_stamps() -> dict[str, Any]:
    old = NOW - 8 * DAY
    return {
        "tasks/t-done/state": stamp(old),
        "tasks/t-done/rank": stamp(old),
        "tasks/t-done/group_members": stamp(old),
        "tasks/t-finished/pr_url": stamp(old),
        "tasks/t-out/out_of_scope": stamp(old),
        "tasks/t-open/state": stamp(old),
        "tasks/t-recent/state": stamp(old),
        "tasks/t-recent/done": stamp(NOW - DAY),
        "followups/f-done/done": stamp(old),
        "phases/p-done/done": stamp(old),
        "questions/q-out/out_of_scope": stamp(old),
        "notes/n-done/done": stamp(old),
        "chat": stamp(old),
    }


@pytest.mark.feature("ledger-stamp-retention")
def test_only_the_stamps_of_items_closed_over_a_week_ago_are_dropped_and_their_rank_and_group_stay() -> None:
    meta = {"stamps": old_stamps()}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert set(meta["stamps"]) == {
        "tasks/t-done/rank",
        "tasks/t-done/group_members",
        "tasks/t-open/state",
        "tasks/t-recent/state",
        "tasks/t-recent/done",
        "notes/n-done/done",
        "chat",
    }
    assert meta[stamp_retention.PRUNE_AT] == NOW + stamp_retention.EVERY_MS


@pytest.mark.feature("ledger-stamp-retention")
def test_an_item_closed_exactly_a_week_ago_keeps_its_stamps_until_a_moment_later() -> None:
    edge = NOW - stamp_retention.RETAINED_MS
    stamps = {"tasks/t-done/state": stamp(edge)}
    assert stamp_retention.expired(doc(), stamps, NOW) == []
    assert stamp_retention.expired(doc(), stamps, NOW + 1) == ["tasks/t-done/state"]


@pytest.mark.feature("ledger-stamp-retention")
def test_a_stamp_without_a_time_counts_as_old() -> None:
    stamps = {"tasks/t-done/state": {"rev": 1, "by": "eng"}}
    assert stamp_retention.expired(doc(), stamps, NOW) == ["tasks/t-done/state"]


@pytest.mark.feature("ledger-stamp-retention")
def test_the_prune_runs_again_only_once_its_next_time_comes() -> None:
    meta: dict[str, Any] = {"stamps": {"tasks/t-done/state": stamp(NOW - 8 * DAY)}}
    meta[stamp_retention.PRUNE_AT] = NOW + 1
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert "tasks/t-done/state" in meta["stamps"]
    stamp_retention.keep_stamps(doc(), meta, NOW + 1)
    assert meta["stamps"] == {}
    assert meta[stamp_retention.PRUNE_AT] == NOW + 1 + stamp_retention.EVERY_MS


@pytest.mark.feature("ledger-stamp-retention")
def test_a_backlog_over_the_cap_drains_from_the_newest_stamps_after_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stamp_retention, "CAP", 2)
    old = NOW - 8 * DAY
    meta: dict[str, Any] = {"stamps": {f"tasks/t-done/f{n}": stamp(old) for n in range(4)}}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert list(meta["stamps"]) == ["tasks/t-done/f0", "tasks/t-done/f1"]
    resumed = NOW + stamp_retention.PAUSE_MS
    assert meta[stamp_retention.PRUNE_AT] == resumed
    stamp_retention.keep_stamps(doc(), meta, resumed - 1)
    assert len(meta["stamps"]) == 2
    stamp_retention.keep_stamps(doc(), meta, resumed)
    assert meta["stamps"] == {}
    assert meta[stamp_retention.PRUNE_AT] == resumed + stamp_retention.EVERY_MS


@pytest.mark.feature("ledger-stamp-retention")
def test_a_ledger_without_stamps_records_no_prune() -> None:
    meta: dict[str, Any] = {"stamps": {}}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta == {"stamps": {}}


@pytest.mark.feature("ledger-stamp-retention")
def test_a_write_that_changes_nothing_drops_no_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [NOW - 8 * DAY]
    repo = ledger(tmp_path, monkeypatch, clock)
    close(repo, "t1")
    clock[0] = NOW
    _, rejected = repo.apply_ops("ledger", changes=[{"path": "tasks/missing/done", "value": True}])
    assert rejected == ["tasks/missing/done"]
    assert "tasks/t1/done" in stamps(repo)
