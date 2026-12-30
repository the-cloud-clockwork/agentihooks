from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.drills import work_ledger, work_sources
from scripts.drills.work_compare import compare_snapshots
from tests.drills.test_work_compare_contract import saved


def task_copy(changed: Any = None) -> dict[str, Any]:
    result = saved()
    result["observations"] = {
        "records": {"started_ms": 100, "ended_ms": 200},
        "bus": {"started_ms": 300, "ended_ms": 400},
        "ledger:drill": {"started_ms": 410, "ended_ms": 420},
    }
    result["work"] = [
        {
            "id": '["drill","task","old-task"]',
            "kind": "task",
            "swarm": "drill",
            "key": "old-task",
            "state": "claimed",
            "owner": "engineer",
            "generation": 2,
            "changed_ms": changed,
        }
    ]
    return result


@pytest.mark.feature("drill-task-presence-before-time")
@pytest.mark.parametrize(
    ("fields", "verdict"),
    [
        ({}, "present"),
        ({"state": "done"}, "settled"),
        ({"state": "done", "generation": 0, "owner": ""}, "settled"),
        ({"generation": 3, "owner": "successor"}, "reclaimed"),
    ],
)
def test_surviving_task_needs_no_change_time(fields: dict[str, Any], verdict: str) -> None:
    before = task_copy()
    after = copy.deepcopy(before)
    after["work"][0].update(fields)
    result = compare_snapshots(before, after)
    assert result[verdict] == before["work"]
    assert result["unproven"] == result["lost"] == []


@pytest.mark.feature("drill-task-presence-before-time")
@pytest.mark.parametrize(
    ("changed", "verdict"), [(None, "unproven"), (False, "unproven"), (-1, "unproven"), (50, "lost"), (250, "unproven")]
)
def test_missing_task_still_requires_a_valid_old_time(changed: Any, verdict: str) -> None:
    before = task_copy(changed)
    after = copy.deepcopy(before)
    after["work"] = []
    result = compare_snapshots(before, after)
    assert result[verdict][0]["key"] == "old-task"
    assert result["present"] == result["settled"] == result["reclaimed"] == []
    if verdict == "unproven":
        assert result["lost"] == []
        assert result["unproven"][0]["reason"] == (
            "last change is between source readings" if changed == 250 else "source keeps no valid last change time"
        )


@pytest.mark.feature("drill-task-presence-before-time")
@pytest.mark.parametrize("fields", [{"generation": 1}, {"state": "open"}, {"owner": "other"}, {"owner": ""}])
@pytest.mark.parametrize(("changed", "verdict"), [(None, "unproven"), (50, "lost"), (250, "unproven")])
def test_backwards_task_is_never_present(fields: dict[str, Any], changed: Any, verdict: str) -> None:
    before = task_copy(changed)
    after = copy.deepcopy(before)
    after["work"][0].update(fields)
    result = compare_snapshots(before, after)
    assert result[verdict][0]["key"] == "old-task"
    assert result["present"] == result["settled"] == result["reclaimed"] == []


@pytest.mark.feature("drill-task-presence-before-time")
def test_surviving_tasks_do_not_hide_an_untimed_missing_task() -> None:
    before = task_copy()
    after = copy.deepcopy(before)
    before["work"].append({**before["work"][0], "id": "missing", "key": "missing"})
    result = compare_snapshots(before, after)
    assert [row["key"] for row in result["present"]] == ["old-task"]
    assert [row["key"] for row in result["unproven"]] == ["missing"]
    assert result["lost"] == []


@pytest.mark.feature("drill-task-presence-before-time")
def test_task_source_uses_real_field_stamps_and_events(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {
        "tasks": [{"id": "old-task", "state": "done"}, {"id": "event-only"}, {"id": "unknown"}],
        "_meta": {
            "rev": 999999,
            "updated_at": 999999,
            "stamps": {
                "tasks/old-task/state": {"at": 50},
                "tasks/old-task/title": {"at": 70},
                "tasks/unknown/state": {"at": 0},
                "tasks/old-task-extra/state": {"at": 999},
            },
            "events": [
                {"target": "tasks/old-task", "at": 60},
                {"target": "tasks/event-only/comments", "at": 80},
                {"target": "tasks/unknown", "at": False},
                {"target": "phases/old-task", "at": 999},
            ],
        },
    }
    original = copy.deepcopy(data)
    request = MagicMock(return_value={"data": data})
    monkeypatch.setattr(work_ledger.ledger, "client", lambda _: SimpleNamespace(request=request))
    token = work_sources.TIMESTAMPS.set(True)
    try:
        rows = work_ledger.task_rows("drill")
    finally:
        work_sources.TIMESTAMPS.reset(token)
    assert [row["changed_ms"] for row in rows] == [70, 80, None]
    assert data == original
    request.assert_called_once_with("drill", "export", {"since": 0, "parts": ["tasks", "_meta"]})


@pytest.mark.feature("drill-task-presence-before-time")
@pytest.mark.parametrize(("claim_time", "expected"), [(100, 100), (None, None)])
def test_task_copy_keeps_source_time_and_unknown_claim_bounds(claim_time: int | None, expected: int | None) -> None:
    redis = MagicMock()
    key = f"{work_sources.PREFIX}:drill:claim:old-task"
    redis.scan_iter.return_value = iter([key])
    redis.pipeline.return_value.__enter__.return_value.execute.return_value = ["successor", "3"]
    redis.hgetall.return_value = {}
    redis.changed_ms.return_value = claim_time
    token = work_sources.TIMESTAMPS.set(True)
    try:
        [row], _ = work_sources.redis_tasks(redis, "drill", [{"id": "old-task", "state": "claimed", "changed_ms": 50}])
    finally:
        work_sources.TIMESTAMPS.reset(token)
    assert row["changed_ms"] == expected
    assert row["owner"] == "successor"
    assert row["generation"] == 3
