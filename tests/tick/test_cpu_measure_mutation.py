import json
from pathlib import Path
from typing import Any

import pytest

from scripts.tick.cpu_measure import main, measure
from tests.tick.test_cpu_measure import CONTROLLER, FIXTURES, WINDOWS, capture


def arguments(path: Path) -> list[str]:
    return [
        "--input",
        str(path),
        "--controller",
        "controller-a",
        "--version",
        "image:1.0",
        "--window",
        "before:0:60000",
    ]


@pytest.mark.feature("tick-cpu-measurement")
def test_in_process_cli_matches_golden_bytes(capsys: pytest.CaptureFixture[str]) -> None:
    path = FIXTURES / "capture.json"
    before = path.read_bytes()
    expected = json.loads((FIXTURES / "expected.json").read_text())
    assert main(arguments(path)) == 0
    assert capsys.readouterr().out == json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n"
    assert path.read_bytes() == before
    assert measure(json.loads(before), WINDOWS, CONTROLLER) == expected


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("flag", ["--input", "--controller", "--version", "--window"])
def test_cli_requires_explicit_arguments(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    argv = arguments(FIXTURES / "capture.json")
    index = argv.index(flag)
    del argv[index : index + 2]
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert f"required: {flag}" in capsys.readouterr().err


@pytest.mark.feature("tick-cpu-measurement")
def test_cli_describes_read_only_measurement(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    paragraphs = [" ".join(block.split()) for block in capsys.readouterr().out.split("\n\n")]
    assert "Measure captured tick CPU and placement outcomes without changing the controller." in paragraphs


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize(("flag", "reason"), [("--controller", "controller_id"), ("--version", "controller_version")])
def test_cli_rejects_mismatched_identity(flag: str, reason: str, capsys: pytest.CaptureFixture[str]) -> None:
    argv = arguments(FIXTURES / "capture.json")
    argv[argv.index(flag) + 1] = "other"
    assert main(argv) == 1
    assert json.loads(capsys.readouterr().out)["errors"] == [reason]


@pytest.mark.feature("tick-cpu-measurement")
def test_cli_rejects_nonfinite_output(tmp_path: Path) -> None:
    source = capture()
    source["steps"][0]["reaped_child_cpu_s"] = float("nan")
    path = tmp_path / "capture.json"
    path.write_text(json.dumps(source))
    with pytest.raises(ValueError, match="Out of range float values"):
        main(arguments(path))


@pytest.mark.feature("tick-cpu-measurement")
def test_optional_timing_fallback_and_unpaired_steps_are_retained() -> None:
    source = capture()
    source["steps"][0]["rss_bytes"] = 4096
    source["steps"].append({"pass_id": "pass-000", "step": "timing only", "own_cpu_s": 0.125})
    source["records"].append({"pass_id": "pass-000", "step": "record only", "outcome": "skipped"})
    result = measure(source, WINDOWS, CONTROLLER)
    steps = {step["step"]: step for step in result["windows"][0]["samples"][0]["steps"]}
    assert steps["reap"]["rss_bytes"] == 4096
    assert "rss_bytes" not in steps["reap"]["gaps"]
    assert steps["timing only"]["own_cpu_s"] == 0.125
    assert steps["record only"]["outcome"] == "skipped"


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("stream", ["steps", "records"])
def test_missing_entire_pass_stream_preserves_failed_samples(stream: str) -> None:
    source = capture()
    source[stream] = [row for row in source[stream] if row["pass_id"] != "pass-000"]
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["accepted"] is False
    assert "missing_measurement" in result["errors"]
    window = result["windows"][0]
    assert window["accepted"] is False
    assert len(window["samples"]) == 60
    assert len(window["samples"][0]["steps"]) == 4
    if stream == "records":
        assert window["summary"]["outcomes"] == {
            name: {"missing": 1, "ok": 59} for name in ("reap", "quota notice", "dispatch seat", "expert seats")
        }


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize("outcome", ["skipped", "cut", "late"])
def test_expert_drop_summary_preserves_failure_reason(outcome: str) -> None:
    source = capture()
    source["records"][3]["outcome"] = outcome
    result = measure(source, WINDOWS, CONTROLLER)
    assert result["errors"] == ["placement_outcome"]
    assert result["windows"][0]["summary"]["expert_drops"] == 1
    assert result["windows"][0]["summary"]["outcomes"]["expert seats"] == {"ok": 59, outcome: 1}


@pytest.mark.feature("tick-cpu-measurement")
@pytest.mark.parametrize(
    ("outcome", "flags", "starts", "drops"),
    [
        ("ok", {}, 60, 0),
        ("late", {}, 60, 1),
        ("failed", {}, 60, 0),
        ("cut", {"cut": True}, 60, 1),
        ("skipped", {"skipped": True}, 59, 1),
        ("skipped", {"skipped": True, "rested": True}, 59, 1),
        ("held", {"held": True}, 59, 0),
        ("dropped", {}, 59, 0),
        (None, {}, 59, 0),
    ],
)
def test_expert_starts_count_only_steps_that_began(
    outcome: str | None, flags: dict[str, bool], starts: int, drops: int
) -> None:
    source = capture()
    record = source["records"][3]
    record.update(flags, outcome=outcome, start_s=record["ready_s"])
    summary = measure(source, WINDOWS, CONTROLLER)["windows"][0]["summary"]
    assert summary["expert_starts"] == starts
    assert summary["expert_drops"] == drops


@pytest.mark.feature("tick-cpu-measurement")
def test_window_of_skipped_experts_reports_no_starts() -> None:
    source = capture()
    for record in source["records"]:
        if record["step"] == "expert seats":
            record.update(outcome="skipped", skipped=True, start_s=record["ready_s"])
    summary = measure(source, WINDOWS, CONTROLLER)["windows"][0]["summary"]
    assert summary["expert_starts"] == 0
    assert summary["expert_drops"] == 60


@pytest.mark.feature("tick-cpu-measurement")
def test_missing_outcome_has_distinct_coverage_error() -> None:
    source = capture()
    source["steps"][0].pop("outcome")
    assert measure(source, WINDOWS, CONTROLLER)["errors"] == ["missing_measurement", "timing_outcome"]


@pytest.mark.feature("tick-cpu-measurement")
def test_missing_controller_reports_identity_gaps() -> None:
    source = capture()
    source.pop("controller")
    assert measure(source, WINDOWS, CONTROLLER)["errors"] == ["controller_id", "controller_pid", "controller_version"]


@pytest.mark.feature("tick-cpu-measurement")
def test_cpu_summary_retains_fractional_precision() -> None:
    source = capture()
    for row in source["steps"]:
        row["own_cpu_s"] = 0
    source["steps"][0]["own_cpu_s"] = 0.12345678901234
    assert measure(source, WINDOWS, CONTROLLER)["windows"][0]["summary"]["own_cpu_s"] == 0.123456789012


@pytest.mark.feature("tick-cpu-measurement")
def test_samples_sort_by_time_independent_of_pass_identifier() -> None:
    source = capture()
    for row in source["passes"]:
        row["start_ms"] = 59000 - row["start_ms"]
        row["end_ms"] = row["start_ms"] + 900
    result = measure(source, WINDOWS, CONTROLLER)
    assert [sample["pass_id"] for sample in result["windows"][0]["samples"]] == [
        f"pass-{index:03d}" for index in reversed(range(60))
    ]


@pytest.mark.feature("tick-cpu-measurement")
def test_exact_window_edges_preserve_complete_passes() -> None:
    source: dict[str, Any] = capture()
    for row in source["passes"]:
        row["start_ms"] += 1000
        row["end_ms"] += 1000
    source["passes"][-1]["end_ms"] = 61000
    source["passes"].append({"pass_id": "prior", "start_ms": 0, "end_ms": 1000, "outcome": "success"})
    result = measure(source, [{"name": "before", "start_ms": 1000, "end_ms": 61000}], CONTROLLER)
    assert result["accepted"] is True
    assert result["windows"][0]["complete_passes"] == 60
    assert len(result["windows"][0]["samples"]) == 60
