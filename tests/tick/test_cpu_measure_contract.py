import copy
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.tick.cpu_measure import main, measure
from tests.tick.test_cpu_measure import CONTROLLER, WINDOWS, capture


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("stream", ["passes", "steps", "records"])
@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("controller_id", "other", "controller_id"),
        ("controller_version", "other", "controller_version"),
        ("pid", 99, "controller_pid"),
    ],
)
def test_identity_checks_every_stream(stream: str, field: str, value: Any, error: str) -> None:
    source = capture(70)
    source[stream][0][field] = value
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is False
    assert result["errors"] == [error]


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("field", ["id", "version", "pid"])
@pytest.mark.parametrize("missing", [True, False])
def test_explicit_controller_must_match(field: str, missing: bool) -> None:
    source = capture()
    controller = CONTROLLER.copy()
    if missing:
        source["controller"].pop(field)
    else:
        controller[field] = "other"
    result = measure(source, WINDOWS, controller)
    assert result["accepted"] is False
    assert f"controller_{field}" in result["errors"]


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("field", ["own_cpu_s", "wall_s", "ready_s", "start_s", "budget_s"])
@pytest.mark.parametrize("value", [None, -1, True, "0", float("inf"), float("nan")])
def test_invalid_core_measurements_are_gaps(field: str, value: Any) -> None:
    source = capture()
    stream = "steps" if field in ("own_cpu_s", "wall_s") else "records"
    source[stream][0][field] = value
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is False
    assert "missing_measurement" in result["errors"]


@pytest.mark.feature("tick-cpu-measurement")
def test_zero_cpu_and_offsets_are_observed_values() -> None:
    source = capture()
    for row in source["steps"]:
        row["own_cpu_s"] = 0
        row["wall_s"] = 0
    for row in source["records"]:
        row["ready_s"] = 0
        row["start_s"] = 0
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is True
    assert result["windows"][0]["summary"]["own_cpu_s"] == 0
    assert result["windows"][0]["summary"]["expert_starts"] == 60
    assert result["windows"][0]["summary"]["reap"] == {"count": 60, "median_s": 0, "p95_s": 0}


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("stream", ["steps", "records"])
def test_duplicate_and_orphan_measurements_fail(stream: str) -> None:
    source = capture()
    source[stream].append(source[stream][0].copy())
    assert measure(source, WINDOWS, CONTROLLER)["errors"] == ["duplicate_step"]
    source[stream][-1]["pass_id"] = "unknown"
    assert measure(source, WINDOWS, CONTROLLER)["errors"] == ["orphan_measurement"]


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("outcome", [None, "stopped", "error"])
def test_pass_and_timing_outcomes_fail(outcome: str | None) -> None:
    source = capture()
    source["passes"][0]["outcome"] = outcome
    assert measure(source, WINDOWS, CONTROLLER)["errors"] == ["pass_outcome"]
    source["passes"][0]["outcome"] = "success"
    source["steps"][0]["outcome"] = outcome
    assert "timing_outcome" in measure(source, WINDOWS, CONTROLLER)["errors"]
    source["steps"][0]["outcome"] = "success"
    source["records"][0]["outcome"] = outcome
    assert "reap_outcome" in measure(source, WINDOWS, CONTROLLER)["errors"]


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize(
    "windows",
    [
        [],
        [{"name": "x", "start_ms": 1, "end_ms": 1}],
        [{"name": "x", "start_ms": 5, "end_ms": 1}],
        [{"name": "x", "start_ms": -1, "end_ms": 60000}],
    ],
)
def test_invalid_windows_fail(windows: list[dict[str, Any]]) -> None:
    result = measure(capture(), windows, CONTROLLER)
    assert result["accepted"] is False
    assert "window_names" in result["errors"] or "invalid_window" in result["errors"]


@pytest.mark.feature("tick-cpu-measurement")
def test_adjacent_windows_preserve_all_passes_and_optional_values() -> None:
    source = capture(120)
    optional = {
        "end_s": 0.5,
        "lane_deadline_s": 20,
        "payload_count": 4,
        "payload_bytes": 1024,
        "rss_bytes": 4096,
        "resource_limits": {"cpu.max": "100000 100000"},
    }
    for row in source["records"]:
        row.update(optional)
    before = copy.deepcopy(source)
    windows = [*WINDOWS, {"name": "after", "start_ms": 60000, "end_ms": 120000}]
    result = measure(source, windows, CONTROLLER)
    assert source == before
    assert result["accepted"] is True
    assert [window["complete_passes"] for window in result["windows"]] == [60, 60]
    assert [sample["pass_id"] for sample in result["windows"][1]["samples"]] == [
        f"pass-{index:03d}" for index in range(60, 120)
    ]
    sample = result["windows"][0]["samples"][0]["steps"][0]
    assert all(sample[key] == value for key, value in optional.items())
    assert sample["gaps"] == []
    child = result["windows"][0]["process_global_child_cpu"]
    assert len(child) == 240
    assert child[0] == {"pass_id": "pass-000", "observed_during": "dispatch seat", "reaped_child_cpu_s": 9.0}
    assert result["windows"][0]["summary"]["outcomes"] == {
        name: {"ok": 60} for name in ("reap", "quota notice", "dispatch seat", "expert seats")
    }


@pytest.mark.feature("tick-cpu-measurement")
def test_boundary_passes_cannot_be_hidden() -> None:
    source = capture(70)
    windows = [{"name": "before", "start_ms": 500, "end_ms": 70000}]
    result = measure(source, windows, CONTROLLER)
    assert result["errors"] == ["partial_pass"]
    assert result["windows"][0]["complete_passes"] == 69
    assert len(result["windows"][0]["samples"]) == 70
    source["passes"][0].pop("start_ms")
    assert "missing_pass_start" in measure(source, WINDOWS, CONTROLLER)["errors"]
    source["schema_version"] = 2
    assert "schema_version" in measure(source, WINDOWS, CONTROLLER)["errors"]


@pytest.mark.feature("tick-cpu-measurement")
def test_main_returns_failed_acceptance_as_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "capture.json"
    path.write_text(json.dumps(capture(59)))
    assert (
        main(
            [
                "--input",
                str(path),
                "--controller",
                "controller-a",
                "--version",
                "image:1.0",
                "--window",
                "before:0:60000",
            ]
        )
        == 1
    )
    result = json.loads(capsys.readouterr().out)
    assert result["errors"] == ["too_few_passes"]
    assert result["schema_version"] == 1


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize(("start", "end", "errors", "complete"), [(0, 0, [], 70), (1, 0, ["partial_pass"], 69)])
def test_started_passes_survive_boundary_selection(start: int, end: int, errors: list[str], complete: int) -> None:
    source = capture(70)
    source["passes"][0].update(start_ms=start, end_ms=end)
    result = measure(source, [{"name": "before", "start_ms": 0, "end_ms": 70000}], CONTROLLER)
    window = result["windows"][0]
    assert len(window["samples"]) == 70
    assert window["complete_passes"] == complete
    assert result["errors"] == errors
    assert result["accepted"] is (not errors)
