"""Writes drop the stamps of items closed over a week ago and keep every other stamp."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import sqlite, stamp_retention
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from scripts.swarm_v2 import master_fence
from tests.swarm_ledger.narrow_write_cases import claim_op
from tests.swarm_ledger.test_repository_outbox import CONTENT
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large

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
    monkeypatch.setattr(stamp_retention, "EVERY_REVISIONS", 1)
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
            None,
        ],
        "followups": [{"id": "f-done", "done": True}, {"id": "t-done", "done": True}],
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
        "tasks/t-done/group_members/history": stamp(old),
        "tasks/t-finished/pr_url": stamp(old),
        "tasks/t-finished/plan/lines": stamp(old),
        "tasks/t-out/out_of_scope": stamp(old),
        "tasks/t-open/state": stamp(old),
        "tasks/t-recent/done": stamp(NOW - DAY),
        "tasks/t-recent/state": stamp(old),
        "followups/f-done/done": stamp(old),
        "followups/t-done/done": stamp(NOW - DAY),
        "phases/p-done/done": stamp(old),
        "questions/q-out/out_of_scope": stamp(old),
        "notes/n-done/done": stamp(old),
        "chat": stamp(old),
    }


@pytest.mark.feature("ledger-stamp-retention")
def test_only_the_stamps_of_items_closed_over_a_week_ago_are_dropped_and_their_rank_and_group_stay() -> None:
    meta: dict[str, Any] = {"rev": stamp_retention.EVERY_REVISIONS, "stamps": old_stamps()}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert set(meta["stamps"]) == {
        "tasks/t-done/rank",
        "tasks/t-done/group_members",
        "tasks/t-open/state",
        "tasks/t-recent/state",
        "tasks/t-recent/done",
        "followups/t-done/done",
        "notes/n-done/done",
        "chat",
    }


@pytest.mark.feature("ledger-stamp-retention")
def test_a_closed_item_a_master_decided_keeps_its_owner_for_a_reopen_after_expiry_and_prune() -> None:
    record = {"seat": "master@sw", "rev": 5}
    meta: dict[str, Any] = {
        "rev": stamp_retention.EVERY_REVISIONS,
        "master_decisions": {"followups/f-done": record},
        "stamps": {
            "followups/f-done/done": {"at": NOW - 8 * DAY, "rev": 5, "by": "master@sw"},
            "phases/p-done/done": stamp(NOW - 8 * DAY),
        },
    }
    assert master_fence.current(record, "followups/f-done", meta["stamps"], 0)
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert list(meta["stamps"]) == ["followups/f-done/done"]
    assert master_fence.current(record, "followups/f-done", meta["stamps"], 0)


@pytest.mark.feature("ledger-stamp-retention")
def test_an_item_closed_exactly_a_week_ago_keeps_its_stamps_until_a_moment_later() -> None:
    edge = NOW - stamp_retention.RETAINED_MS
    stamps = {"tasks/t-done/state": stamp(edge)}
    assert stamp_retention.expired(doc(), stamps, NOW) == []
    assert stamp_retention.expired(doc(), stamps, NOW + 1) == ["tasks/t-done/state"]


@pytest.mark.feature("ledger-stamp-retention")
def test_a_stamp_without_a_time_counts_as_time_zero() -> None:
    stamps = {"tasks/t-done/state": {"rev": 1, "by": "eng"}}
    assert stamp_retention.expired(doc(), stamps, NOW) == ["tasks/t-done/state"]
    assert stamp_retention.expired(doc(), stamps, stamp_retention.RETAINED_MS + 1) == ["tasks/t-done/state"]
    assert stamp_retention.expired(doc(), stamps, stamp_retention.RETAINED_MS) == []


@pytest.mark.feature("ledger-stamp-retention")
def test_the_prune_runs_only_on_a_revision_that_is_a_multiple_of_its_period() -> None:
    period = stamp_retention.EVERY_REVISIONS
    meta: dict[str, Any] = {"rev": period - 1, "stamps": {"tasks/t-done/state": stamp(NOW - 8 * DAY)}}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert "tasks/t-done/state" in meta["stamps"]
    meta["rev"] = period
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta == {"rev": period, "stamps": {}}


@pytest.mark.feature("ledger-stamp-retention")
def test_a_backlog_over_the_cap_drains_from_the_last_stamps_over_later_periods(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stamp_retention, "CAP", 2)
    period = stamp_retention.EVERY_REVISIONS
    old = NOW - 8 * DAY
    meta: dict[str, Any] = {"rev": period, "stamps": {f"tasks/t-done/f{n}": stamp(old) for n in range(4)}}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert list(meta["stamps"]) == ["tasks/t-done/f0", "tasks/t-done/f1"]
    meta["rev"] = period + 1
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert len(meta["stamps"]) == 2
    meta["rev"] = 2 * period
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta["stamps"] == {}


@pytest.mark.feature("ledger-stamp-retention")
def test_a_ledger_without_stamps_records_no_prune() -> None:
    meta: dict[str, Any] = {"stamps": {}}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta == {"stamps": {}}


@pytest.mark.feature("ledger-stamp-retention")
def test_a_write_that_changes_nothing_drops_no_stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stamp_retention, "EVERY_REVISIONS", 1)
    clock = [NOW - 8 * DAY]
    repo = ledger(tmp_path, monkeypatch, clock)
    close(repo, "t1")
    clock[0] = NOW
    _, rejected = repo.apply_ops("ledger", changes=[{"path": "tasks/missing/done", "value": True}])
    assert rejected == ["tasks/missing/done"]
    assert "tasks/t1/done" in stamps(repo)


@pytest.mark.feature("ledger-stamp-retention")
def test_the_narrow_claim_write_drops_no_stamp_and_the_next_full_write_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stamp_retention, "EVERY_REVISIONS", 1)
    repo = large(tmp_path, tasks=3)
    clock = [NOW - 8 * DAY]
    monkeypatch.setattr(repo.domain, "now_ms", lambda: clock[0])
    repo.apply_ops(LARGE, changes=[{"path": "tasks/t1/done", "value": True}])
    clock[0] = NOW
    assert repo.apply_task_update(LARGE, claim_op("t2")) is not None
    assert "tasks/t1/done" in repo.read(LARGE, "_meta.stamps")["_meta"]["stamps"]
    repo.apply_ops(LARGE, ops=[CHAT])
    assert "tasks/t1/done" not in repo.read(LARGE, "_meta.stamps")["_meta"]["stamps"]


def seeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expired: int, kept: int
) -> tuple[SQLiteLedgerRepository, dict[str, Any], int]:
    monkeypatch.setattr(stamp_retention, "EVERY_REVISIONS", 1)
    clock = [NOW - 8 * DAY]
    repo = ledger(tmp_path, monkeypatch, clock)
    close(repo, "t1")
    clock[0] = NOW
    held = {f"tasks/t2/f{n}": stamp(NOW - 8 * DAY) for n in range(kept)}
    state = repo.export_document("ledger")
    state["_meta"]["stamps"].update({f"tasks/t1/f{n}": stamp(NOW - 8 * DAY) for n in range(expired)})
    state["_meta"]["stamps"].update(held)
    repo.import_document("ledger", state, replace=True)
    return repo, held, len([path for path in state["_meta"]["stamps"] if path.startswith("tasks/t1/")])


def stamp_rows(paths: str) -> list[Any]:
    return [part for part in (json.loads(path) for path in json.loads(paths)) if part[:2] == ["_meta", "stamps"]]


def pruned(paths: str) -> int:
    return sum(1 for part in stamp_rows(paths) if len(part) == 3 and part[2].startswith("tasks/t1/"))


def moved(paths: str) -> int:
    return sum(1 for part in stamp_rows(paths) if len(part) == 3 and not part[2].startswith("tasks/t1/"))


def whole_reload(*_: object) -> Any:
    raise AssertionError("a host reloaded the whole ledger")


@pytest.mark.timeout(180)
@pytest.mark.feature("ledger-stamp-retention")
def test_a_prune_of_over_five_thousand_stamps_writes_several_path_changes_and_never_a_whole_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, kept, expired = seeded(tmp_path, monkeypatch, 6000, 1000)
    host = SQLiteLedgerRepository(repo.path)
    host.get_document("ledger")
    writes = 9
    for n in range(writes):
        repo.apply_ops("ledger", ops=[{**CHAT, "id": f"m{n}"}])
    with repo.connect() as connection:
        recorded = [
            paths
            for (paths,) in connection.execute(
                "SELECT paths FROM row_changes WHERE slug=? ORDER BY generation DESC LIMIT ?", ("ledger", writes)
            )
        ]
    assert len(recorded) == writes
    assert "null" not in recorded
    counts = [pruned(paths) for paths in reversed(recorded)]
    assert counts[0] == 800
    assert all(count <= 800 for count in counts)
    assert sum(counts) == expired
    assert len([count for count in counts if count]) >= 2
    assert all(moved(paths) <= pruned(paths) + 1 for paths in recorded)
    cold = SQLiteLedgerRepository(repo.path).get_document("ledger")["_meta"]["stamps"]
    monkeypatch.setattr(sqlite, "load", whole_reload)
    assert list(host.get_document("ledger")["_meta"]["stamps"].items()) == list(cold.items())
    left = stamps(repo)
    assert [path for path in left if path.startswith("tasks/t1/")] == []
    assert {path: left[path] for path in kept} == kept


@pytest.mark.feature("ledger-stamp-retention")
def test_a_second_pass_after_the_move_prunes_only_expired_stamps_and_keeps_every_kept_stamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stamp_retention, "CAP", 2)
    period = stamp_retention.EVERY_REVISIONS
    old = NOW - 8 * DAY
    kept = {"tasks/t-open/state": stamp(old), "tasks/t-recent/done": stamp(NOW - DAY), "chat": stamp(old)}
    held = {f"tasks/t-done/f{n}": stamp(old) for n in range(3)} | {path: dict(value) for path, value in kept.items()}
    meta: dict[str, Any] = {"rev": period, "stamps": held}
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert list(held) == ["tasks/t-done/f0", "tasks/t-recent/done", "chat", "tasks/t-open/state"]
    meta["rev"] = 2 * period
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta["stamps"] is held
    assert list(held) == ["tasks/t-open/state", "tasks/t-recent/done", "chat"]
    assert held == kept


@pytest.mark.feature("ledger-stamp-retention")
def test_a_prune_that_reaches_the_end_of_the_map_moves_only_kept_stamps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stamp_retention, "CAP", 2)
    old = NOW - 8 * DAY
    meta: dict[str, Any] = {
        "rev": stamp_retention.EVERY_REVISIONS,
        "stamps": {"tasks/t-done/f0": stamp(old), "tasks/t-done/f1": stamp(old), "chat": stamp(old)},
    }
    stamp_retention.keep_stamps(doc(), meta, NOW)
    assert meta["stamps"] == {"chat": stamp(old)}
