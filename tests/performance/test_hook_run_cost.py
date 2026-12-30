import json
import os
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not os.environ.get("PROOF_REPORT_DIR")
    or "tests/performance/test_hook_run_cost.py" not in os.environ.get("TEST_PATHS", "").split(),
    reason="Explicit CI diagnostic only",
)
@pytest.mark.timeout(720)
def test_fresh_hook_cost_replay() -> None:
    from tests.performance.hook_cost_probe import replay

    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "hook-cost"
    report = replay(folder)
    assert report["events"]
    expected = {
        (target, event, concurrency, profiled)
        for target in ("claude", "codex")
        for event in report["events"]
        for concurrency in (1, 20)
        for profiled in (False, True)
    }
    actual = {(row["target"], row["event"], row["concurrency"], row["profiled"]) for row in report["runs"]}
    assert actual == expected
    assert all(row["cpu_seconds"] > 0 and row["wall_seconds"] > 0 for row in report["runs"])
    assert all(row["exit_code"] == 0 for row in report["runs"]), report["failures"]
    assert all(row["exit_code"] == 2 for row in report["refusals"]), report["refusals"]
    assert len(report["refusals"]) == 6
    reasons = {"credential": "reading .env", "protected-push": "main/master", "first-read": "seat brief"}
    for row in report["refusals"]:
        expected_reason = reasons[row["refusal"]]
        assert expected_reason in row.get("diagnostic", ""), row
    assert {tuple(key) for key in report["function_groups"]} == {key[:3] for key in expected}
    assert (folder / "functions.tsv").is_file()
    assert (folder / "raw.json").is_file()
    assert (folder / "table.md").is_file()
    print(json.dumps(report["summary"], sort_keys=True))
