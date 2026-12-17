import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.ledger_load import gate, shard

ROOT = Path(__file__).resolve().parents[2]
BOUNDS = {"cpu_ms_per_request": 1.5, "write_p95_s": 2.0}
WRITE_BREACH = "write p95 2.500s exceeds 2.0s"
CPU_BREACH = "read server CPU held 1.19 cores over 10s, budget 1.0"


def measure(cost: float | None = 30.0, write: float | None = 0.1, breaches: tuple = (), faults: tuple = ()) -> dict:
    return {
        "seconds": 90.0,
        "write_p95_s": write,
        "cpu_ms_per_request": cost,
        "errors": 0,
        "problems": [*breaches, *faults],
        "breaches": list(breaches),
    }


def log(*measures: dict) -> str:
    return "\n".join(["ledger load-gate: 1000 tasks", *(json.dumps(found) for found in measures)])


def logs(
    base: dict | None = None, head: dict | None = None, base_alone: dict | None = None, head_alone: dict | None = None
) -> dict[str, str]:
    runs = {"base": base, "head": head, "base-alone": base_alone, "head-alone": head_alone}
    return {name: log(found or measure()) for name, found in runs.items()}


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_alone_in_budget_and_head_alone_regressed_is_red() -> None:
    problems, notes = shard.grade(logs(head_alone=measure(write=2.5, breaches=(WRITE_BREACH,))), BOUNDS)
    assert problems == [f"head-alone: {WRITE_BREACH}"]
    assert notes[-1] == "base alone held the absolute budget, so head alone is graded against it"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_both_side_by_side_runs_over_budget_and_head_within_ratio_is_green_and_says_how_it_was_graded() -> None:
    contended = logs(
        base=measure(40.0, 4.982, breaches=("write p95 4.982s exceeds 2.0s",)),
        head=measure(44.0, 2.253, breaches=("write p95 2.253s exceeds 2.0s", CPU_BREACH)),
    )
    problems, notes = shard.grade(contended, BOUNDS)
    assert problems == []
    assert notes[0] == "server CPU per request: base 40.000, head 44.000, head over base 1.100x, bound 1.5x"
    assert notes[2].startswith("side by side budget breaches are graded by the runs alone instead: write p95 4.982s")


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(
    ("head", "problem"),
    [
        (
            measure(48.0, 2.0, breaches=(CPU_BREACH,)),
            "head server CPU per request is 1.600x base on this runner, beyond the 1.5x bound",
        ),
        (measure(30.0, 9.0), "head write p95 is 2.250x base on this runner, beyond the 2.0x bound"),
    ],
)
def test_base_over_budget_side_by_side_and_head_beyond_ratio_is_red(head: dict, problem: str) -> None:
    base = measure(30.0, 4.0, breaches=("write p95 4.000s exceeds 2.0s",))
    problems, _ = shard.grade(logs(base=base, head=head), BOUNDS)
    assert len(problems) == 1 and problems[0].startswith(problem)


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_and_head_both_over_budget_alone_fail_closed_however_close_the_ratio() -> None:
    over = measure(30.0, 2.5, breaches=(WRITE_BREACH,))
    problems, notes = shard.grade(logs(base_alone=over, head_alone=over), BOUNDS)
    assert problems == [
        f"base alone broke the absolute budget ({WRITE_BREACH}), so this runner cannot grade it and the shard fails"
        " closed"
    ]
    assert notes[-1] == "base alone broke the absolute budget"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_head_fault_is_red_in_the_side_by_side_and_the_alone_run() -> None:
    died = "a ledger server background thread died"
    problems, _ = shard.grade(logs(head=measure(faults=(died,)), head_alone=measure(faults=(died,))), BOUNDS)
    assert problems == [f"head: {died}", f"head-alone: {died}"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_ratio_compares_the_first_side_by_side_measures_not_a_lone_repeat() -> None:
    head = log(measure(31.0, 2.4, breaches=("write p95 2.400s exceeds 2.0s",)), measure(31.0, 0.1))
    found = {**logs(base=measure(30.0, 1.9)), "head": head}
    problems, notes = shard.grade(found, BOUNDS)
    assert problems == []
    assert notes[1] == "write p95: base 1.900, head 2.400, head over base 1.263x, bound 2.0x"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_run_without_a_gradable_measure_is_red() -> None:
    assert shard.grade({**logs(), "base-alone": ""}, BOUNDS) == (["the base-alone run printed no load measure"], [])
    bare = log({"seconds": 90.0, "write_p95_s": 0.1})
    assert shard.grade({**logs(), "head": bare}, BOUNDS)[0] == [
        "the head run printed a load measure that names no problems and budget breaches"
    ]
    assert shard.grade(logs(head=measure(cost=None)), BOUNDS)[0] == [
        "server CPU per request was not measured side by side on both base and head"
    ]
    assert shard.grade(logs(base=measure(write=0.0)), BOUNDS)[0] == [
        "base measured write p95 0.0, so no head over base ratio exists"
    ]
    assert shard.grade(logs(), {"write_p95_s": 2.0})[0] == [
        "no recorded same architecture pair bounds server CPU per request"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_gate_that_exited_non_zero_without_a_problem_in_its_measure_is_red() -> None:
    found = logs(base=measure(breaches=("write p95 2.1s exceeds 2.0s",)))
    assert shard.grade(found, BOUNDS, ("base",))[0] == []
    assert shard.grade(found, BOUNDS, ("base", "head-alone"))[0] == [
        "the head-alone load gate exited non-zero though its graded measure names no problem"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_bounds_cover_only_measures_every_recorded_pair_carries() -> None:
    pairs = [
        [{"cpu_ms_per_request": 30.0, "write_p95_s": 0.1}, {"cpu_ms_per_request": 33.0, "write_p95_s": 0.1}],
        [{"cpu_ms_per_request": 30.0, "write_p95_s": 0.2}, {"cpu_ms_per_request": 27.0, "write_p95_s": 0.1}],
    ]
    assert shard.ratio_bounds({"runs": {"1": pairs}}) == {"cpu_ms_per_request": 1.34, "write_p95_s": 2.0}
    assert shard.ratio_bounds({"runs": {"1": [[{"write_p95_s": 0.1}, {"write_p95_s": 0.1}]]}}) == {"write_p95_s": 1.0}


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
def test_the_gate_measures_server_cpu_per_completed_request() -> None:
    results = {"writes": [0.1] * 10, "reads": [0.1] * 10, "item_reads": [0.1] * 60}
    assert gate.requests_served(results) == 100
    samples = [(0.0, [1.0, 2.0]), (45.0, [1.5, 3.0]), (90.0, [2.0, 4.0])]
    assert gate.cpu_ms_per_request(samples, 100) == 30.0
    assert gate.cpu_ms_per_request(samples[:1], 100) is None
    assert gate.cpu_ms_per_request(samples, 0) is None


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_command_prints_its_grading_and_fails_only_on_problems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    history = tmp_path / "history.json"
    history.write_text(json.dumps({"runs": {"1": [[measure(30.0, 0.1), measure(30.0, 0.1)]]}}))
    found = logs(base=measure(30.0, 4.0, breaches=("write p95 4.000s exceeds 2.0s",)), head=measure(30.0, 3.0))
    argv = ["--history", str(history)]
    for name, text in found.items():
        (tmp_path / f"{name}.log").write_text(text)
        argv += [f"--{name}", str(tmp_path / f"{name}.log")]
    assert shard.main(argv) == 0
    out = capsys.readouterr().out
    assert '"bounds": {"cpu_ms_per_request": 1.0, "write_p95_s": 1.0}' in out
    assert "::notice::side by side budget breaches are graded by the runs alone instead" in out
    assert out.rstrip().endswith("shard grade: green")
    (tmp_path / "head.log").write_text(log(measure(36.0, 3.0)))
    assert shard.main(argv) == 1
    assert "::error::head server CPU per request is 1.200x base" in capsys.readouterr().out


def run_load_step(tmp_path: Path, measures: dict[str, dict]) -> subprocess.CompletedProcess[str]:
    load = yaml.safe_load((ROOT / ".github/workflows/hierarchy-cpu.yml").read_text())["jobs"]["load"]
    [command] = [step["run"] for step in load["steps"] if "tests.ledger_load.memory" in step.get("run", "")]
    workspace = tmp_path / "workspace"
    (workspace / "load-evidence").mkdir(parents=True)
    for side in ("base", "head"):
        package = workspace / side / "scripts" / "swarm_ledger"
        package.mkdir(parents=True)
        for module in (package.parent / "__init__.py", package / "__init__.py", package / "ledger_server.py"):
            module.touch()
    for name, found in measures.items():
        (tmp_path / f"{name}.measure").write_text(log(found) + "\n")
    history = tmp_path / "history.json"
    history.write_text(json.dumps({"runs": {"1": [[measure(30.0, 0.1), measure(30.0, 0.1)]]}}))
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1" != -c ]] || exec "$REAL_PYTHON" "$@"\n'
        '[[ "$2" != tests.ledger_load.shard ]] || PYTHONPATH="$REPO" exec "$REAL_PYTHON" "$@" --history "$HISTORY"\n'
        'run="${PWD##*/}"\n'
        '[[ "$*" != *-alone* ]] || run="$run-alone"\n'
        'cat "$MEASURES/$run.measure"\n'
        'grep -q \'"problems": \\[\\]\' "$MEASURES/$run.measure"\n'
    )
    python.chmod(0o755)
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    return subprocess.run(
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
            "BUDGETS": "budgets",
            "HISTORY": str(history),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(("head_alone_write", "status"), [(0.1, 0), (2.5, 1)])
def test_the_load_step_runs_each_side_alone_after_the_pair_and_lets_the_shard_grade_decide(
    tmp_path: Path, head_alone_write: float, status: int
) -> None:
    breach = ("write p95 4.000s exceeds 2.0s",)
    measures = {
        "base": measure(30.0, 4.0, breaches=breach),
        "head": measure(30.0, 3.5, breaches=breach),
        "base-alone": measure(30.0, 0.3, faults=("server log tail",)),
        "head-alone": measure(31.0, head_alone_write, breaches=(WRITE_BREACH,) if head_alone_write > 2 else ()),
    }
    result = run_load_step(tmp_path, measures)
    assert result.returncode == status, result.stdout + result.stderr
    exited = "base head base-alone" + (" head-alone" if status else "")
    assert f"the load gate exited non-zero on {exited};" in result.stdout
    assert f"shard grade: {'green' if status == 0 else 'red'}" in result.stdout
