import os
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not os.environ.get("PROOF_REPORT_DIR")
    or "tests/performance/test_trace_run_cost.py" not in os.environ.get("TEST_PATHS", "").split(),
    reason="Explicit CI diagnostic only",
)
@pytest.mark.timeout(600)
def test_trace_workers_are_in_complete_action_cpu() -> None:
    from tests.performance.trace_cost_probe import replay

    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "trace-cost"
    report = replay(folder)
    assert {row["target"] for row in report["sessions"]} == {"claude", "codex"}
    assert {row["trace_enabled"] for row in report["sessions"]} == {False, True}
    assert all(row["tools"] == 5 and row["whole_cpu"] > 0 for row in report["sessions"])
    for row in report["sessions"]:
        assert row["exit_code"] == 0
        assert all(event["exit_code"] == 0 for event in row["events"])
        if row["trace_enabled"]:
            assert row["detached_cpu"] > 0
            assert row["detached_count"] > 0
            assert row["uploads"] > 0
            assert row["trace_cpu"] > 0 and row["trace_count"] > 0
    assert {(row["target"], row["isolated_event"]) for row in report["event_traces"]} == {
        (target, event) for target in ("claude", "codex") for event in report["request_events"]
    }
    assert all(row["trace_cpu"] > 0 and row["uploads"] > 0 for row in report["event_traces"])
    assert report["uploader"]
    assert all(row["cpu_seconds"] > 0 for row in report["uploader"])
    assert all(row["exit_code"] == 0 or (row["exit_code"] == 1 and row["deferred"]) for row in report["uploader"])
    completed = {
        (row["target"], row["turns"], row["mode"], row["stage"]): row
        for row in report["uploader"]
        if row["mode"] in ("fresh", "resident")
    }
    for target in ("claude", "codex"):
        for turns in (32, 1024):
            for stage in ("cold", "repeat", "append") if turns == 32 else ("final",):
                if stage == "final":
                    for mode in ("fresh", "resident"):
                        completed[target, turns, mode, stage] = [
                            row
                            for row in report["uploader"]
                            if row["target"] == target and row["turns"] == turns and row["mode"] == mode
                        ][-1]
                fresh = completed[target, turns, "fresh", stage]
                resident = completed[target, turns, "resident", stage]
                for measured in (fresh, resident):
                    assert measured["exit_code"] == 0
                    assert not measured["deferred"]
                    assert measured["accepted_bytes"] == measured["source_bytes"]
                assert fresh["accepted_bytes"] == resident["accepted_bytes"]
    assert (folder / "raw.json").is_file()
    assert (folder / "table.md").is_file()
