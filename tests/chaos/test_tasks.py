import json
from pathlib import Path

import pytest

from tests.chaos import tasks

pytestmark = pytest.mark.unit


def _write(path: Path, *lines: dict[str, object]) -> None:
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")


def test_content_seeds_the_given_count_of_ready_tasks_in_the_eng_lane() -> None:
    seed = tasks.content(3)

    assert len(seed["tasks"]) == 3
    assert all(task["lane"] == tasks.LANE for task in seed["tasks"])
    assert seed["phases"] and seed["title"]


def test_history_counts_one_successor_after_the_cut_for_a_plainly_launched_task(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    _write(
        path,
        {"t": 1_000, "kind": "launched", "task": "t1", "name": "a"},
        {"t": 5_000, "kind": "launched", "task": "t2", "name": "b"},
    )

    found = tasks.history(path, ["t1", "t2"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 1
    assert found["t1"]["one_owner_at_every_moment"] is True
    assert found["t1"]["working_at_the_end"] is True
    assert tasks.misses(found) == []


def test_history_names_a_task_with_no_successor_after_the_cut(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    _write(
        path,
        {"t": 1_000, "kind": "launched", "task": "t1", "name": "a"},
        {"t": 2_000, "kind": "reaped", "task": "t1", "name": "a"},
    )

    found = tasks.history(path, ["t1"], cut_at_ms=5_000)

    assert found["t1"]["successors_after_the_cut"] == 0
    assert found["t1"]["working_at_the_end"] is False
    assert tasks.misses(found) == ["task t1 had 0 successors after the cut, not one"]


def test_history_names_a_task_with_two_successors_after_the_cut(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    _write(
        path,
        {"t": 5_000, "kind": "launched", "task": "t1", "name": "a"},
        {"t": 6_000, "kind": "reaped", "task": "t1", "name": "a"},
        {"t": 7_000, "kind": "launched", "task": "t1", "name": "b"},
    )

    found = tasks.history(path, ["t1"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 2
    assert found["t1"]["one_owner_at_every_moment"] is True
    assert tasks.misses(found) == ["task t1 had 2 successors after the cut, not one"]


def test_history_names_two_owners_of_one_task_at_the_same_moment(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    _write(
        path,
        {"t": 1_000, "kind": "launched", "task": "t1", "name": "a"},
        {"t": 2_000, "kind": "launched", "task": "t1", "name": "b"},
        {"t": 3_000, "kind": "reaped", "task": "t1", "name": "a"},
    )

    found = tasks.history(path, ["t1"], cut_at_ms=1_500)

    assert found["t1"]["successors_after_the_cut"] == 1
    assert found["t1"]["one_owner_at_every_moment"] is False
    assert tasks.misses(found) == ["task t1 had two owners holding it at the same time"]


def test_history_reads_nothing_for_a_journal_that_was_never_written(tmp_path: Path) -> None:
    found = tasks.history(tmp_path / "missing.jsonl", ["t1"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 0
    assert found["t1"]["working_at_the_end"] is False


def test_history_skips_a_journal_line_cut_off_mid_write(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps({"t": 1_000, "kind": "launched", "task": "t1", "name": "a"}) + '\n{"t": 2000, "ki')

    found = tasks.history(path, ["t1"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 1
