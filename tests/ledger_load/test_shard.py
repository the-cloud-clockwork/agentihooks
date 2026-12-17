import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.ledger_load import gate, record_pairs, shard

ROOT = Path(__file__).resolve().parents[2]
LIMITS = {"cores": 1.0, "read_cores": 1.0, "write_p95_s": 2.0}
CPU_BREACH = "read server CPU held 1.19 cores over 10s, budget 1.0"


def measure(
    cost: float | None = 30.0,
    write: float | None = 0.1,
    read: float | None = 0.9,
    breaches: tuple = (),
    faults: tuple = (),
) -> dict:
    found = {"seconds": 90.0, "write_p95_s": write, "cpu_ms_per_request": cost, "busiest_cores": 0.05, "errors": 0}
    if read is not None:
        found["read_busiest_cores"] = read
    return {**found, "problems": [*breaches, *faults], "breaches": list(breaches), "budget": dict(LIMITS)}


def history(tolerance_read: float = 1.05, costs: tuple[float, float] = (30.0, 33.0)) -> dict:
    side = {"cpu_ms_per_request": costs[0], "write_p95_s": 0.1}
    alone = {"busiest_cores": 0.05, "read_busiest_cores": tolerance_read, "write_p95_s": 0.2, "budget": LIMITS}
    return {
        "runs": {"1": [[side, {**side, "cpu_ms_per_request": costs[1]}], [side, side]]},
        "alone": {"1": [[alone, {**alone, "read_busiest_cores": 0.9}]]},
    }


HISTORY = history()


def log(*measures: dict) -> str:
    return "\n".join(["ledger load-gate: 1000 tasks", *(json.dumps(found) for found in measures)])


def logs(
    base: dict | None = None, head: dict | None = None, base_alone: dict | None = None, head_alone: dict | None = None
) -> dict[str, str]:
    runs = {"base": base, "head": head, "base-alone": base_alone, "head-alone": head_alone}
    return {name: log(found or measure()) for name, found in runs.items()}


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_alone_in_budget_and_head_alone_regressed_is_red() -> None:
    problems, notes = shard.grade(logs(head_alone=measure(read=1.2, breaches=(CPU_BREACH,))), HISTORY)
    assert problems == ["head alone exceeded the absolute budget: read server CPU 1.200 over 1.0 x 1.05"]
    assert notes[-1] == "base alone held the budget, so head alone is graded within the 1.05x same code tolerance"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_same_code_within_the_recorded_tolerance_is_green_and_says_how_it_was_graded() -> None:
    contended = logs(
        base=measure(40.0, 4.982, breaches=("write p95 4.982s exceeds 2.0s",)),
        head=measure(41.0, 2.253, 1.19, breaches=("write p95 2.253s exceeds 2.0s", CPU_BREACH)),
        base_alone=measure(read=1.04, breaches=("read server CPU held 1.04 cores over 10s, budget 1.0",)),
        head_alone=measure(read=1.03, breaches=("read server CPU held 1.03 cores over 10s, budget 1.0",)),
    )
    problems, notes = shard.grade(contended, HISTORY)
    assert problems == []
    assert notes[0] == "server CPU per request: base 40.000, head 41.000, head over base 1.025x, bound 1.21x"
    assert notes[1] == "write p95 is reported, not graded: head over base 0.452x side by side"
    assert notes[2].startswith("side by side budget breaches are graded by the runs alone instead: write p95 4.982s")


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_head_beyond_the_cpu_per_request_ratio_is_red_whatever_its_latency() -> None:
    problems, _ = shard.grade(logs(base=measure(30.0, 4.0), head=measure(52.0, 1.0)), HISTORY)
    assert problems == [
        "head server CPU per request is 1.733x base on this runner, beyond the 1.21x bound of the recorded same code"
        " pairs"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_write_p95_side_by_side_is_reported_and_never_graded() -> None:
    problems, notes = shard.grade(logs(base=measure(30.0, 0.5), head=measure(30.0, 5.0)), HISTORY)
    assert problems == []
    assert "write p95 is reported, not graded: head over base 10.000x side by side" in notes


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_base_alone_over_the_tolerance_fails_closed_and_says_it_is_not_a_head_regression() -> None:
    over = measure(read=1.08, breaches=("read server CPU held 1.08 cores over 10s, budget 1.0",))
    problems, notes = shard.grade(logs(base_alone=over, head_alone=over), HISTORY)
    assert problems == [
        "base exceeded the absolute budget alone (read server CPU 1.080 over 1.0 x 1.05), so the shard fails closed:"
        " not a head regression"
    ]
    assert notes[-1] == "base alone exceeded the budget within the 1.05x same code tolerance"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_tolerance_past_its_cap_names_the_environment_unfit_and_is_red() -> None:
    problems, _ = shard.grade(logs(), history(tolerance_read=1.2))
    assert problems == [
        "recorded same code runs alone overshoot the budget by 1.2x, past the 1.1x cap: this environment is unfit to"
        " grade the absolute budget"
    ]
    assert shard.grade(logs(), {"runs": HISTORY["runs"]})[0] == [
        "no recorded same code alone run sets the budget tolerance"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_tolerance_is_the_widest_same_code_overshoot_of_the_budget_and_at_least_one() -> None:
    assert shard.alone_tolerance(history(tolerance_read=1.059)) == 1.059
    assert shard.alone_tolerance(history(tolerance_read=0.8)) == 1.0
    assert shard.alone_tolerance({"alone": {}}) is None


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_head_fault_is_red_in_the_side_by_side_and_the_alone_run() -> None:
    died = "a ledger server background thread died"
    problems, _ = shard.grade(logs(head=measure(faults=(died,)), head_alone=measure(faults=(died,))), HISTORY)
    assert problems == [f"head: {died}", f"head-alone: {died}"]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_ratio_compares_the_first_side_by_side_measures_not_a_lone_repeat() -> None:
    head = log(measure(31.0, 2.4, breaches=("write p95 2.400s exceeds 2.0s",)), measure(60.0, 0.1))
    problems, notes = shard.grade({**logs(base=measure(30.0, 1.9)), "head": head}, HISTORY)
    assert problems == []
    assert notes[0] == "server CPU per request: base 30.000, head 31.000, head over base 1.033x, bound 1.21x"


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_run_without_a_gradable_measure_is_red() -> None:
    assert shard.grade({**logs(), "base-alone": ""}, HISTORY) == (["the base-alone run printed no load measure"], [])
    bare = log({"seconds": 90.0, "write_p95_s": 0.1})
    assert shard.grade({**logs(), "head": bare}, HISTORY)[0] == [
        "the head run printed a load measure that names no problems, budget breaches and budget"
    ]
    assert shard.grade(logs(head=measure(cost=None)), HISTORY)[0] == [
        "server CPU per request was not measured side by side on both base and head"
    ]
    assert shard.grade(logs(base=measure(cost=0.0)), HISTORY)[0] == [
        "base measured server CPU per request 0.0, so no head over base ratio exists"
    ]
    assert shard.grade(logs(), {"alone": HISTORY["alone"]})[0] == [
        "no recorded same code pair bounds server CPU per request"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_a_gate_that_exited_non_zero_without_a_problem_in_its_measure_is_red() -> None:
    found = logs(base=measure(breaches=("write p95 2.1s exceeds 2.0s",)))
    assert shard.grade(found, HISTORY, ("base",))[0] == []
    assert shard.grade(found, HISTORY, ("base", "head-alone"))[0] == [
        "the head-alone load gate exited non-zero though its graded measure names no problem"
    ]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_bound_is_the_widest_same_code_ratio_times_the_spread() -> None:
    assert shard.ratio_bounds(HISTORY) == {"cpu_ms_per_request": 1.21}
    assert shard.ratio_bounds({"runs": {}}) == {}


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_committed_history_sets_a_bound_and_a_tolerance_inside_its_cap() -> None:
    committed = json.loads(shard.HISTORY.read_text())
    assert len(shard.pairs(committed, "runs")) >= 5 and len(shard.pairs(committed, "alone")) >= 5
    assert set(committed["runs"]) == set(committed["alone"])
    assert 1.0 < shard.ratio_bounds(committed)["cpu_ms_per_request"] < 1.5
    tolerance = shard.alone_tolerance(committed)
    assert tolerance is not None and 1.0 <= tolerance <= shard.TOLERANCE_CAP


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_recording_a_run_keeps_the_side_by_side_and_alone_pairs_under_its_run_id(tmp_path: Path) -> None:
    for number in (1, 2):
        folder = tmp_path / f"load-pair-{number}"
        folder.mkdir()
        for name, found in logs(head_alone=measure(read=1.02)).items():
            (folder / f"{name}.log").write_text(found)
    (tmp_path / "load-pair-3").mkdir()
    recorded = record_pairs.record({"runs": {"0": []}}, "9", sorted(tmp_path.iterdir()))
    assert list(recorded["runs"]) == ["0", "9"] and len(recorded["runs"]["9"]) == 2
    assert recorded["runs"]["9"][0] == [
        {"cpu_ms_per_request": 30.0, "write_p95_s": 0.1},
        {"cpu_ms_per_request": 30.0, "write_p95_s": 0.1},
    ]
    assert recorded["alone"]["9"][0][1] == {
        "busiest_cores": 0.05,
        "read_busiest_cores": 1.02,
        "write_p95_s": 0.1,
        "budget": LIMITS,
    }
    assert json.loads(record_pairs.dump(recorded)) == recorded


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
    recorded = tmp_path / "history.json"
    recorded.write_text(json.dumps(HISTORY))
    found = logs(base=measure(30.0, 4.0, breaches=("write p95 4.000s exceeds 2.0s",)), head=measure(30.0, 3.0))
    argv = ["--history", str(recorded)]
    for name, text in found.items():
        (tmp_path / f"{name}.log").write_text(text)
        argv += [f"--{name}", str(tmp_path / f"{name}.log")]
    assert shard.main(argv) == 0
    out = capsys.readouterr().out
    assert '"bounds": {"cpu_ms_per_request": 1.21}, "alone_tolerance": 1.05, "cap": 1.1' in out
    assert "::notice::side by side budget breaches are graded by the runs alone instead" in out
    assert out.rstrip().endswith("shard grade: green")
    (tmp_path / "head.log").write_text(log(measure(40.0, 3.0)))
    assert shard.main(argv) == 1
    assert "::error::head server CPU per request is 1.333x base" in capsys.readouterr().out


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
    recorded = tmp_path / "history.json"
    recorded.write_text(json.dumps(HISTORY))
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$1" != -c ]] || exec "$REAL_PYTHON" "$@"\n'
        '[[ "$2" != tests.ledger_load.shard ]] || PYTHONPATH="$REPO" exec "$REAL_PYTHON" "$@" --history "$HISTORY"\n'
        'run="${PWD##*/}"\n'
        '[[ "$*" != *-alone* ]] || run="$run-alone"\n'
        '[[ "$*" != *-alone-retry* || ! -f "$MEASURES/$run-retry.measure" ]] || run="$run-retry"\n'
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
            "HISTORY": str(recorded),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(("head_alone_read", "status"), [(0.9, 0), (1.2, 1)])
def test_the_load_step_runs_each_side_alone_after_the_pair_and_lets_the_shard_grade_decide(
    tmp_path: Path, head_alone_read: float, status: int
) -> None:
    breach = ("write p95 4.000s exceeds 2.0s",)
    measures = {
        "base": measure(30.0, 4.0, breaches=breach),
        "head": measure(30.0, 3.5, breaches=breach),
        "base-alone": measure(30.0, 0.3, faults=("server log tail",)),
        "head-alone": measure(31.0, 0.2, head_alone_read, breaches=(CPU_BREACH,) if status else ()),
    }
    result = run_load_step(tmp_path, measures)
    assert result.returncode == status, result.stdout + result.stderr
    exited = "base head base-alone" + (" head-alone" if status else "")
    assert f"the load gate exited non-zero on {exited};" in result.stdout
    assert f"shard grade: {'green' if status == 0 else 'red'}" in result.stdout


@pytest.mark.feature("ledger-load-shard-ratio-grade")
@pytest.mark.parametrize(("retry_read", "status"), [(0.95, 0), (1.2, 3)])
def test_a_shard_that_failed_closed_repeats_the_runs_alone_once_and_grades_the_repeat(
    tmp_path: Path, retry_read: float, status: int
) -> None:
    over = measure(read=1.2, breaches=("read server CPU held 1.20 cores over 10s, budget 1.0",))
    measures = {
        "base": measure(),
        "head": measure(),
        "base-alone": over,
        "head-alone": measure(),
        "base-alone-retry": measure(read=retry_read, breaches=() if retry_read < 1 else over["breaches"]),
    }
    result = run_load_step(tmp_path, measures)
    assert result.returncode == status, result.stdout + result.stderr
    assert result.stdout.count("the runs alone are repeated once under the lost runner rule") == 1
    assert (tmp_path / "workspace/load-evidence/base-alone-first.log").read_text().count(
        '"read_busiest_cores": 1.2'
    ) == 1
    assert f"shard grade: {'green' if status == 0 else 'red'}" in result.stdout.rsplit("lost runner rule", 1)[1]


@pytest.mark.feature("ledger-load-shard-ratio-grade")
def test_the_command_exits_three_only_when_failing_closed_is_the_one_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded = tmp_path / "history.json"
    recorded.write_text(json.dumps(HISTORY))
    over = measure(read=1.2, breaches=("read server CPU held 1.20 cores over 10s, budget 1.0",))
    for head, status in ((measure(), shard.FAILED_CLOSED_EXIT), (measure(60.0), 1)):
        argv = ["--history", str(recorded)]
        for name, text in logs(head=head, base_alone=over).items():
            (tmp_path / f"{name}.log").write_text(text)
            argv += [f"--{name}", str(tmp_path / f"{name}.log")]
        assert shard.main(argv) == status
    capsys.readouterr()
