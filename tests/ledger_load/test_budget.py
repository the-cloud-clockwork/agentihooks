import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.ledger_load import budget, shard

ROOT = Path(__file__).resolve().parents[2]
LIMITS = {"cores": 1.0, "read_cores": 1.0, "write_p95_s": 2.0}
ALONE = {"busiest_cores": 0.05, "read_busiest_cores": 1.059, "write_p95_s": 0.2, "budget": LIMITS}
HISTORY = {"runs": {}, "alone": {"1": [[ALONE, {**ALONE, "read_busiest_cores": 0.9}]]}}
RECORDED = {
    "49946256183 clean": (
        ((1.005, 0.505), (0.977, 0.191), (0.977, 0.401), (0.978, 0.513), (1.059, 1.278)),
        ((0.981, 0.605), (0.976, 0.161), (1.024, 1.327), (0.979, 0.383), (1.039, 0.92)),
    ),
    "49964581897 clean": (
        ((1.01, 1.6), (1.107, 1.743), (1.021, 0.841), (1.028, 1.081), (1.024, 0.3)),
        ((0.976, 0.379), (1.008, 1.002), (1.057, 2.092), (0.993, 0.818), (0.951, 0.319)),
    ),
    "49985106500 clean": (
        ((1.029, 0.798), (0.894, 1.387), (1.013, 0.666), (0.833, 0.107), (0.876, 0.188)),
        ((1.071, 0.36), (0.977, 0.154), (0.915, 0.167), (1.078, 0.82), (1.045, 0.567)),
    ),
    "49958774298 ratio plant": (
        ((0.886, 0.137), (1.011, 0.61), (1.014, 0.734), (0.924, 0.219), (0.964, 0.612)),
        ((1.422, 0.37), (1.557, 2.031), (1.436, 2.751), (1.49, 0.324), (1.296, 1.749)),
    ),
    "49958778894 budget plant": (
        ((0.945, 0.227), (0.954, 0.482), (0.979, 1.05), (1.028, 0.298), (1.062, 1.058)),
        ((1.01, 3.979), (1.035, 3.509), (1.106, 4.362), (0.963, 2.978), (1.044, 3.474)),
    ),
}


def alone(read: float = 0.9, write: float = 0.2) -> dict:
    found = {**ALONE, "read_busiest_cores": read, "write_p95_s": write, "problems": [], "breaches": []}
    return {"seconds": 90.0, **found}


def shards(base: list[dict], head: list[dict]) -> list[dict]:
    return [{"base-alone": before, "head-alone": after} for before, after in zip(base, head)]


def recorded(name: str) -> list[dict]:
    base, head = RECORDED[name]
    return shards([alone(*found) for found in base], [alone(*found) for found in head])


def write_pairs(folder: Path, found: list[dict]) -> list[Path]:
    pairs = []
    for number, runs in enumerate(found, 1):
        pair = folder / f"load-pair-{number}"
        pair.mkdir(parents=True)
        for side, measure in runs.items():
            (pair / f"{side}.log").write_text(f"ledger load-gate: 1000 tasks\n{json.dumps(measure)}\n")
        pairs.append(pair)
    return pairs


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_one_shard_over_the_budget_does_not_decide_when_the_median_holds() -> None:
    head = [alone(1.2, 3.0), alone(), alone(), alone(), alone()]
    problems, notes = budget.grade(shards([alone()] * 5, head), HISTORY)
    assert problems == []
    assert "head-alone read server CPU: median 0.900 of [1.2, 0.9, 0.9, 0.9, 0.9], budget 1.0 x 1.059" in notes


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_head_median_over_the_budget_within_the_tolerance_is_a_head_regression() -> None:
    problems, _ = budget.grade(shards([alone()] * 5, [alone(1.1)] * 3 + [alone()] * 2), HISTORY)
    assert problems == ["head median alone exceeded the absolute budget: read server CPU 1.100 over 1.0 x 1.059"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_base_median_over_the_budget_is_an_unfit_environment_and_never_a_head_regression() -> None:
    problems, _ = budget.grade(shards([alone(1.1)] * 5, [alone(1.5, 4.0)] * 5), HISTORY)
    assert problems == [
        "base median alone exceeded the absolute budget (read server CPU 1.100 over 1.0 x 1.059): this environment is"
        " unfit to grade the absolute budget"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_fewer_than_five_measured_shards_is_red() -> None:
    assert budget.grade(shards([alone()] * 4, [alone()] * 4), HISTORY)[0][0] == (
        "4 load shards were given, the median needs 5"
    )
    found = shards([alone()] * 5, [alone()] * 4 + [{}])
    assert budget.grade(found, HISTORY)[0] == [
        f"{label} was measured head-alone on 4 of 5 load shards" for _, _, label in shard.BUDGETED
    ]
    unread = shards([alone()] * 5, [alone()] * 4 + [{**alone(), "read_busiest_cores": None}])
    assert budget.grade(unread, HISTORY)[0] == ["read server CPU was measured head-alone on 4 of 5 load shards"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_missing_or_capped_tolerance_is_red() -> None:
    found = shards([alone()] * 5, [alone()] * 5)
    assert budget.grade(found, {"runs": {}})[0] == ["no recorded same code alone run sets the budget tolerance"]
    capped = {"alone": {"1": [[{**ALONE, "read_busiest_cores": 1.2}, ALONE]]}}
    assert budget.grade(found, capped)[0] == [
        "recorded same code runs alone overshoot the budget by 1.2x, past the 1.1x cap: this environment is unfit to"
        " grade the absolute budget"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize("name", list(RECORDED))
def test_the_recorded_runs_grade_clean_green_and_both_plants_red_on_their_own_budget(name: str) -> None:
    problems, _ = budget.grade(recorded(name), HISTORY)
    expected = {
        "ratio plant": ["head median alone exceeded the absolute budget: read server CPU 1.436 over 1.0 x 1.059"],
        "budget plant": ["head median alone exceeded the absolute budget: write p95 3.509 over 2.0 x 1.059"],
    }
    assert problems == next((found for kind, found in expected.items() if name.endswith(kind)), [])


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_command_reads_the_runs_alone_of_each_pair_folder_and_fails_only_on_problems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_history = tmp_path / "history.json"
    recorded_history.write_text(json.dumps(HISTORY))
    pairs = write_pairs(tmp_path / "clean", recorded("49985106500 clean"))
    assert budget.main(["--history", str(recorded_history), "--pairs", *map(str, pairs)]) == 0
    assert capsys.readouterr().out.rstrip().endswith("budget grade: green")
    pairs = write_pairs(tmp_path / "plant", recorded("49958778894 budget plant"))
    (pairs[0] / "head-alone.log").write_text("ledger load-gate: 1000 tasks\n")
    assert budget.main(["--history", str(recorded_history), "--pairs", *map(str, pairs)]) == 1
    out = capsys.readouterr().out
    assert "::error::write p95 was measured head-alone on 4 of 5 load shards" in out
    assert out.rstrip().endswith("budget grade: red")
    absent = tmp_path / "plant/load-pair-6"
    argv = ["--history", str(recorded_history), "--pairs", *map(str, pairs[1:]), str(absent)]
    assert budget.main(argv) == 1
    out = capsys.readouterr().out
    assert f"::error::{absent} holds no load shard" in out
    assert "::error::4 load shards were given, the median needs 5" in out


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_grade_job_grades_the_budget_on_the_five_load_pairs_even_after_a_failed_shard(tmp_path: Path) -> None:
    grade = yaml.safe_load((ROOT / ".github/workflows/hierarchy-cpu.yml").read_text())["jobs"]["grade"]
    [step] = [step for step in grade["steps"] if "tests.ledger_load.budget" in step.get("run", "")]
    assert step["if"] == "${{ !cancelled() && needs.input-key.outputs.hit != 'true' }}"
    command = step["run"].replace("python ", f"{sys.executable} ")
    write_pairs(tmp_path / "plant/load-evidence", recorded("49958774298 ratio plant"))
    pairs = write_pairs(tmp_path / "failed/load-evidence", recorded("49985106500 clean"))
    for run in pairs[2].iterdir():
        run.unlink()
    pairs[2].rmdir()
    found = {
        name: subprocess.run(
            ["bash", "-e", "-c", command],
            cwd=tmp_path / name,
            env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=60,
        )
        for name in ("plant", "failed")
    }
    assert found["plant"].returncode == 1, found["plant"].stdout + found["plant"].stderr
    assert "head median alone exceeded the absolute budget: read server CPU 1.436" in found["plant"].stdout
    assert found["failed"].returncode == 1, found["failed"].stdout + found["failed"].stderr
    assert "::error::load-evidence/load-pair-3 holds no load shard" in found["failed"].stdout
