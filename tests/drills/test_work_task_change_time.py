from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scripts.drills import work_ledger, work_sources
from scripts.drills.work_compare import compare_snapshots, summary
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


def claimed_copy(task: dict[str, Any], claim: tuple[str, str] | None, claim_time: int | None = 60) -> dict[str, Any]:
    redis = MagicMock()
    key = f"{work_sources.PREFIX}:drill:claim:old-task"
    redis.scan_iter.return_value = iter([key] if claim else [])
    redis.pipeline.return_value.__enter__.return_value.execute.return_value = list(claim or ())
    redis.hgetall.return_value = {}
    redis.changed_ms.return_value = claim_time
    result = task_copy()
    token = work_sources.TIMESTAMPS.set(True)
    try:
        result["work"], _ = work_sources.redis_tasks(redis, "drill", [{"id": "old-task", "changed_ms": 50, **task}])
    finally:
        work_sources.TIMESTAMPS.reset(token)
    return result


@pytest.mark.feature("drill-task-one-claim-counter")
def test_ledger_claim_wins_over_a_store_counter_that_trails_it() -> None:
    task = {"state": "claimed", "claimed_by": "engineer", "claim_generation": 7}
    [row] = claimed_copy(task, ("engineer", "4"), None)["work"]
    assert (row["owner"], row["generation"], row["changed_ms"]) == ("engineer", 7, 50)


@pytest.mark.feature("drill-task-one-claim-counter")
@pytest.mark.parametrize(
    ("task", "verdict"),
    [
        ({"state": "open", "claimed_by": "", "claim_generation": 6}, "reclaimed"),
        ({"state": "claimed", "claimed_by": "engineer", "claim_generation": 7}, "present"),
    ],
)
def test_a_claim_new_in_the_store_is_never_a_lost_task(task: dict[str, Any], verdict: str) -> None:
    before = claimed_copy(task, None)
    after = claimed_copy({"state": "claimed", "claimed_by": "engineer", "claim_generation": 7}, ("engineer", "4"))
    result = compare_snapshots(before, after)
    assert result[verdict] == before["work"]
    assert result["lost"] == result["unproven"] == []


@pytest.mark.feature("drill-task-one-claim-counter")
def test_a_ledger_generation_that_goes_back_is_still_lost() -> None:
    before = claimed_copy({"state": "claimed", "claimed_by": "engineer", "claim_generation": 7}, ("engineer", "4"))
    after = claimed_copy({"state": "claimed", "claimed_by": "former", "claim_generation": 5}, ("former", "3"))
    assert compare_snapshots(before, after)["lost"] == before["work"]


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_summary_names_an_untimed_task_with_its_second_reading() -> None:
    before = task_copy()
    after = copy.deepcopy(before)
    after["work"][0].update(state="open", owner="", generation=1, input_prompt="private words")
    before["work"].append({**before["work"][0], "id": "missing", "key": "missing", "input_prompt": "private words"})
    report = summary(compare_snapshots(before, after))
    assert report["untimed_rows"] == [
        {**task_copy()["work"][0], "second": {"state": "open", "owner": "", "generation": 1}},
        {**task_copy()["work"][0], "id": "missing", "key": "missing", "second": None},
    ]


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_summary_names_the_stream_and_letters_of_untimed_dead_letters() -> None:
    before = task_copy(50)
    after = copy.deepcopy(before)
    [stream] = after["dead"]
    after["dead"][stream] = {"count": before["dead"][stream]["count"] + 1, "ids": ["letter"]}
    assert summary(compare_snapshots(before, after))["untimed_rows"] == [
        {"kind": "dead-letter", "stream": stream, "new": ["letter"]}
    ]


@pytest.mark.feature("drill-task-one-claim-counter")
def test_the_former_owner_of_a_claim_keeps_its_generation_for_its_execution() -> None:
    ledger_row = {"id": "old-task", "state": "claimed", "claimed_by": "successor", "claim_generation": 7}
    redis = MagicMock()
    redis.scan_iter.return_value = iter([f"{work_sources.PREFIX}:drill:claim:old-task"])
    redis.pipeline.return_value.__enter__.return_value.execute.return_value = ["engineer", "3"]
    redis.hgetall.return_value = {}
    sources = {"swarms": ["drill"], "captured_ms": 1, "streams": {}, "dead": {}, "events": []}
    execution = {"id": "run", "kind": "live-execution", "swarm": "drill", "task": "old-task", "name": "engineer"}
    with (
        patch.object(work_ledger, "bus_sources", new=AsyncMock(return_value=sources)),
        patch.object(work_ledger, "state_work", return_value=([], [], {})),
        patch.object(work_ledger, "inbox_work", return_value=[]),
        patch.object(work_ledger, "registry_sources", new=AsyncMock(return_value={"drill": [execution]})),
    ):
        result = asyncio.run(work_ledger.snapshot(object(), redis, tasks={"drill": [ledger_row]}))
    [task, run] = sorted(result["work"], key=lambda row: row["kind"], reverse=True)
    assert (task["owner"], task["generation"]) == ("successor", 7)
    assert run["task_generation"] == 3
