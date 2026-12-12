import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

measure = importlib.import_module("scripts.tick.cpu_measure").measure

FEATURE = "tick-cpu-measurement"
FIXTURES = Path(__file__).parent / "fixtures" / "cpu_measure"
CONTROLLER = {"id": "controller-a", "version": "image:1.0", "pid": 42}
WINDOWS = [{"name": "before", "start_ms": 0, "end_ms": 60000}]


def capture(count: int = 60) -> dict[str, Any]:
    passes = []
    steps = []
    records = []
    for index in range(count):
        pass_id = f"pass-{index:03d}"
        passes.append(
            {"pass_id": pass_id, "start_ms": index * 1000, "end_ms": index * 1000 + 900, "outcome": "success"}
        )
        for name in ("reap", "quota notice", "dispatch seat", "expert seats"):
            steps.append(
                {
                    "pass_id": pass_id,
                    "step": name,
                    "pid": 42,
                    "wall_s": index / 100 + 1,
                    "own_cpu_s": 0.1,
                    "reaped_child_cpu_s": 9.0,
                    "outcome": "success",
                }
            )
            records.append(
                {
                    "pass_id": pass_id,
                    "step": name,
                    "lane": "slow",
                    "outcome": "ok",
                    "ready_s": 0.1,
                    "start_s": 0.2,
                    "wall_s": 0.3,
                    "budget_s": 15,
                }
            )
    return {"schema_version": 1, "controller": CONTROLLER.copy(), "passes": passes, "steps": steps, "records": records}


@pytest.mark.feature("tick-cpu-measurement")
def test_complete_window_is_deterministic() -> None:
    source = capture()
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is True
    assert result["windows"][0]["complete_passes"] == 60
    assert result["windows"][0]["summary"]["reap"] == {"count": 60, "median_s": 1.295, "p95_s": 1.56}
    assert result["windows"][0]["summary"]["expert_starts"] == 60
    assert result["windows"][0]["summary"]["expert_drops"] == 0
    assert result["windows"][0]["summary"]["own_cpu_s"] == pytest.approx(24)
    for key in ("passes", "steps", "records"):
        source[key].reverse()
    assert measure(source, WINDOWS, CONTROLLER) == result


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("count", [0, 1, 59])
def test_short_windows_fail(count: int) -> None:
    assert measure(capture(count), WINDOWS, CONTROLLER)["accepted"] is False


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("name", ["quota notice", "dispatch seat", "expert seats"])
@pytest.mark.parametrize("outcome", ["skipped", "cut", "held", "late", "failed", "rested", "dropped", None])
def test_every_placement_outcome_is_required(name: str, outcome: str | None) -> None:
    source = capture()
    row = next(row for row in source["records"] if row["step"] == name)
    if outcome is None:
        source["records"].remove(row)
    else:
        row["outcome"] = outcome
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is False
    assert len(result["windows"][0]["samples"]) == 60
    if outcome is not None:
        assert any(step["outcome"] == outcome for step in result["windows"][0]["samples"][0]["steps"])


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("stream", ["steps", "records"])
@pytest.mark.parametrize("name", ["reap", "expert seats"])
def test_missing_required_measurement_fails(stream: str, name: str) -> None:
    source = capture()
    source[stream].remove(next(row for row in source[stream] if row["step"] == name))
    assert measure(source, WINDOWS, CONTROLLER)["accepted"] is False


@pytest.mark.feature("tick-cpu-measurement")
def test_missing_cpu_is_a_gap_and_child_cpu_is_not_attributed() -> None:
    source = capture()
    source["steps"][0].pop("own_cpu_s")
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is False
    reap = next(row for row in result["windows"][0]["samples"][0]["steps"] if row["step"] == "reap")
    assert reap["own_cpu_s"] is None
    assert "own_cpu_s" in reap["gaps"]
    assert "reaped_child_cpu_s" not in reap
    assert result["windows"][0]["process_global_child_cpu"][0]["reaped_child_cpu_s"] == 9


@pytest.mark.feature("tick-cpu-measurement")
def test_optional_telemetry_remains_gaps() -> None:
    result = measure(capture(), WINDOWS, CONTROLLER)
    step = result["windows"][0]["samples"][0]["steps"][0]
    for key in ("end_s", "lane_deadline_s", "payload_count", "payload_bytes", "rss_bytes", "resource_limits"):
        assert step[key] is None
        assert key in step["gaps"]
    assert result["accepted"] is True


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("overlap", "overlapping_windows"),
        ("duplicate", "duplicate_pass"),
        ("version", "controller_version"),
        ("controller", "controller_pid"),
        ("partial", "partial_pass"),
        ("missing_end", "missing_pass_end"),
    ],
)
def test_ambiguous_capture_fails(fault: str, reason: str) -> None:
    source = capture(130)
    windows = [{"name": "before", "start_ms": 0, "end_ms": 70000}]
    if fault == "overlap":
        windows.append({"name": "after", "start_ms": 60000, "end_ms": 130000})
    elif fault == "duplicate":
        source["passes"].append(source["passes"][0].copy())
    elif fault == "version":
        source["records"][0]["controller_version"] = "image:2.0"
    elif fault == "controller":
        source["steps"][0]["pid"] = 43
    elif fault == "partial":
        source["passes"][69]["end_ms"] = 70001
    else:
        source["passes"][0].pop("end_ms")
    result = measure(source, windows, CONTROLLER)
    assert result["accepted"] is False
    assert reason in result["errors"]
    assert all(window["complete_passes"] >= 60 for window in result["windows"])
    assert "too_few_passes" not in result["errors"]
    assert "missing_measurement" not in result["errors"]


@pytest.mark.feature("tick-cpu-measurement")
def test_cli_matches_fixture_and_preserves_input(tmp_path: Path) -> None:
    source = FIXTURES / "capture.json"
    before = source.read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.tick.cpu_measure",
            "--input",
            str(source),
            "--controller",
            "controller-a",
            "--version",
            "image:1.0",
            "--window",
            "before:0:60000",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == json.loads((FIXTURES / "expected.json").read_text())
    assert source.read_bytes() == before
