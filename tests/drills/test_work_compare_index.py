from typing import Any

import pytest

from scripts.drills.work_compare import compare_snapshots
from tests.drills.test_work_compare_contract import saved, started, work_row

ROWS = 128


class Counted(dict[str, Any]):
    visits = 0

    def __getitem__(self, key: str) -> Any:
        Counted.visits += int(key == "key")
        return super().__getitem__(key)


@pytest.fixture(autouse=True)
def _no_visits() -> None:
    Counted.visits = 0


def _rows() -> list[dict[str, Any]]:
    return [
        work_row(
            {
                "id": f"work-{i}",
                "key": f"work-{i}",
                "execution": f"execution-{i}",
                "event": f"offer-{i}",
                "task": f"task-{i}",
            }
        )
        for i in range(ROWS)
    ]


@pytest.mark.feature("drill-compare-indexed-evidence")
def test_compare_reads_the_events_of_present_work_with_linear_key_visits() -> None:
    before, after = saved(), saved()
    before["work"], after["work"] = _rows(), _rows()
    after["starts"] = [Counted({**started(f"execution-{i}"), "cause": f"offer-{i}"}) for i in range(ROWS)]

    result = compare_snapshots(before, after)

    assert [row["id"] for row in result["present"]] == [f"work-{i}" for i in range(ROWS)]
    assert Counted.visits <= 8 * ROWS


@pytest.mark.feature("drill-compare-indexed-evidence")
def test_compare_reads_the_tasks_of_missing_work_with_linear_key_visits() -> None:
    before, after = saved(), saved()
    before["work"] = _rows()
    task = {"kind": "task", "swarm": "drill", "state": "done", "generation": 4, "owner": "engineer-one"}
    after["work"] = [Counted({**task, "id": f"task-row-{i}", "key": f"task-{i}"}) for i in range(ROWS)]

    result = compare_snapshots(before, after)

    assert [row["id"] for row in result["settled"]] == [f"work-{i}" for i in range(ROWS)]
    assert Counted.visits <= 8 * ROWS
