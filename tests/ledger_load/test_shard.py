import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.ledger_load import gate, shard

ROOT = Path(__file__).resolve().parents[2]
BOUNDS = {"write_p95_s": 1.39, "cores": 6.45}


def measure(
    write: float | None, cores: float, read: float | None = None, breaches: tuple = (), faults: tuple = ()
) -> dict:
    found = {"seconds": 90.0, "write_p95_s": write, "busiest_cores": cores, "errors": 0}
    if read is not None:
        found["read_busiest_cores"] = read
    return {**found, "problems": [*breaches, *faults], "breaches": list(breaches)}


def log(*measures: dict) -> str:
    return "\n".join(["ledger load-gate: 1000 tasks", *(json.dumps(found) for found in measures)])


CONTENDED_BASE = measure(4.982, 0.264, breaches=("write p95 4.982s exceeds 2.0s",))
DEV_HEAD_UNDER_CONTENTION = measure(
    2.253,
    0.061,
    1.188,
    breaches=("write p95 2.253s exceeds 2.0s", "read server CPU held 1.19 cores over 10s, budget 1.0"),
)


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_in_budget_and_head_regressed_is_red() -> None:
    problems, notes = shard.grade(
        log(measure(0.09, 0.13)), log(measure(2.5, 0.04, 0.5, breaches=("write p95 2.500s exceeds 2.0s",))), BOUNDS
    )
    assert "head: write p95 2.500s exceeds 2.0s" in problems
    assert (
        "head write p95 is 27.78x base on this runner, beyond the 1.39x bound of the recorded green pairs" in problems
    )
    assert notes[-1].startswith("base held the absolute budget on this runner")


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_over_budget_and_head_within_ratio_is_green_and_says_it_was_graded_by_the_ratio_alone() -> None:
    repeat = measure(0.337, 0.219)
    problems, notes = shard.grade(log(CONTENDED_BASE, repeat), log(DEV_HEAD_UNDER_CONTENTION), BOUNDS)
    assert problems == []
    assert notes[0] == "write p95: base 4.982, head 2.253, head over base 0.45x, bound 1.39x"
    assert notes[-1].startswith(
        "base broke the absolute budget on this runner (write p95 4.982s exceeds 2.0s), so this shard is graded by the"
        " head over base ratio alone; head's own budget breaches (write p95 2.253s exceeds 2.0s;"
    )


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(
    ("head", "problem"),
    [
        (measure(8.5, 0.06, 1.1), "head write p95 is 1.71x base on this runner, beyond the 1.39x bound"),
        (measure(3.0, 0.06, 2.3), "head server CPU is 8.94x base on this runner, beyond the 6.45x bound"),
    ],
)
def test_base_over_budget_and_head_beyond_ratio_is_red(head: dict, problem: str) -> None:
    problems, _ = shard.grade(log(CONTENDED_BASE), log(head), BOUNDS)
    assert len(problems) == 1 and problems[0].startswith(problem)


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_head_fault_is_red_even_when_base_broke_the_budget() -> None:
    head = measure(2.0, 0.06, 1.0, faults=("a ledger server background thread died",))
    problems, _ = shard.grade(log(CONTENDED_BASE), log(head), BOUNDS)
    assert problems == ["head: a ledger server background thread died"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_ratio_compares_the_side_by_side_measures_and_the_budget_grades_head_after_its_repeat() -> None:
    first = measure(2.4, 0.03, 0.45, breaches=("write p95 2.400s exceeds 2.0s",))
    problems, notes = shard.grade(log(measure(1.9, 0.12)), log(first, measure(0.1, 0.03, 0.45)), BOUNDS)
    assert problems == []
    assert notes[0] == "write p95: base 1.900, head 2.400, head over base 1.26x, bound 1.39x"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_side_without_a_gradable_measure_is_red() -> None:
    assert shard.grade("", log(measure(0.1, 0.1)), BOUNDS) == (["the base run printed no load measure"], [])
    bare = {"seconds": 90.0, "write_p95_s": 0.1, "busiest_cores": 0.1}
    assert shard.grade(log(measure(0.1, 0.1)), log(bare), BOUNDS)[0] == [
        "the head run printed a load measure that names no problems and budget breaches"
    ]
    problems, _ = shard.grade(log(measure(0.1, 0.1)), log(measure(None, 0.1)), BOUNDS)
    assert problems == ["write p95 was not measured side by side on both base and head"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_bounds_derive_from_the_recorded_green_pairs_and_every_recorded_pair_passes_them() -> None:
    history = json.loads(shard.HISTORY.read_text())
    assert sum(len(run) for run in history["runs"].values()) >= 100
    assert shard.ratio_bounds(history) == BOUNDS
    for run in history["runs"].values():
        for base, head in run:
            assert head["write_p95_s"] / base["write_p95_s"] <= BOUNDS["write_p95_s"]
            assert head["cores"] / base["cores"] <= BOUNDS["cores"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(
    ("problems", "expected"),
    [
        (["write p95 3.0s exceeds 2.0s", "read server CPU held 1.66 cores over 10s, budget 1.0"], [0, 1]),
        (["server CPU held 1.10 cores over 10s, budget 1.0", "80 writes completed of 87 expected"], [0]),
        (["1 requests failed, first: r: TimeoutError: timed out", "a ledger server background thread died"], []),
    ],
)
def test_the_gate_names_only_write_p95_and_server_cpu_as_absolute_budget_breaches(
    problems: list[str], expected: list[int]
) -> None:
    assert gate.breaches(problems) == [problems[index] for index in expected]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_gate_that_exited_non_zero_without_a_problem_in_its_measure_is_red() -> None:
    base, head = log(CONTENDED_BASE), log(measure(0.1, 0.03, 0.4))
    assert shard.grade(base, head, BOUNDS, ("base",))[0] == []
    assert shard.grade(base, head, BOUNDS, ("base", "head"))[0] == [
        "the head load gate exited non-zero though its graded measure names no problem"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_base_that_measured_zero_names_the_missing_ratio() -> None:
    problems, _ = shard.grade(log(measure(0.0, 0.1)), log(measure(0.1, 0.1)), BOUNDS)
    assert problems == ["base measured write p95 0.0, so no head over base ratio exists"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_command_prints_its_grading_and_fails_only_on_problems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base, head = tmp_path / "base.log", tmp_path / "head.log"
    base.write_text(log(CONTENDED_BASE))
    head.write_text(log(DEV_HEAD_UNDER_CONTENTION))
    assert shard.main(["--base", str(base), "--head", str(head)]) == 0
    out = capsys.readouterr().out
    assert '"bounds": {"write_p95_s": 1.39, "cores": 6.45}' in out
    assert "::notice::base broke the absolute budget on this runner" in out
    assert out.rstrip().endswith("shard grade: green")
    head.write_text(log(measure(9.0, 0.06, 1.1)))
    assert shard.main(["--base", str(base), "--head", str(head)]) == 1
    assert "::error::head write p95 is 1.81x base" in capsys.readouterr().out


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(("head_write", "status"), [(2.253, 0), (9.0, 1)])
def test_the_load_step_grades_the_pair_with_the_shard_grade_whatever_each_gate_exits(
    tmp_path: Path, head_write: float, status: int
) -> None:
    load = yaml.safe_load((ROOT / ".github/workflows/hierarchy-cpu.yml").read_text())["jobs"]["load"]
    [command] = [step["run"] for step in load["steps"] if "tests.ledger_load.memory" in step.get("run", "")]
    workspace = tmp_path / "workspace"
    (workspace / "load-evidence").mkdir(parents=True)
    for side in ("base", "head"):
        package = workspace / side / "scripts" / "swarm_ledger"
        package.mkdir(parents=True)
        for module in (package.parent / "__init__.py", package / "__init__.py", package / "ledger_server.py"):
            module.touch()
    measures = {"base": log(CONTENDED_BASE), "head": log({**DEV_HEAD_UNDER_CONTENTION, "write_p95_s": head_write})}
    for side, text in measures.items():
        (tmp_path / f"{side}.measure").write_text(text + "\n")
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1" != -c ]] || exec "$REAL_PYTHON" "$@"\n'
        '[[ "$2" != tests.ledger_load.shard ]] || PYTHONPATH="$REPO" exec "$REAL_PYTHON" "$@"\n'
        'cat "$MEASURES/${PWD##*/}.measure"\n'
        "exit 1\n"
    )
    python.chmod(0o755)
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    result = subprocess.run(
        ["bash", "-e", "-c", command],
        cwd=workspace,
        env={
            **env,
            "PATH": f"{binary}:{env['PATH']}",
            "REAL_PYTHON": sys.executable,
            "REPO": str(ROOT),
            "MEASURES": str(tmp_path),
            "GITHUB_WORKSPACE": str(workspace),
            "PAIR": "1",
            "BASE": "base",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == status, result.stdout + result.stderr
    assert "the load gate exited non-zero on base head" in result.stdout or "on head base" in result.stdout
    assert f"shard grade: {'green' if status == 0 else 'red'}" in result.stdout
