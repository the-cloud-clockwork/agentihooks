"""A statistics part that dies without naming a failing test runs once more, in a job of its own and in the plan job."""

import json
import shlex
import subprocess
from pathlib import Path

import pytest

from scripts.ci_mutation import __main__ as gate
from scripts.ci_mutation import aside, kept, runner
from scripts.ci_mutation.stats import SharedStats
from scripts.feature_checks import mutation_part_again
from scripts.swarm import fresh_proof
from tests import mutation_run

pytestmark = pytest.mark.unit

FAILING = "FAILED tests/test_a.py::test_x - assert 1 == 2\n"
CRASH = "collecting\nSegmentation fault\n\n"
STEPS = {
    "mutation-plan": "Collect every stats part as a parallel process",
    "mutation-stats": "Collect one stats part for every mutation shard",
}


def arguments(job: str) -> list[str]:
    """Return what the job's collect step passes to the mutation gate for the first of two parts."""
    script = next(step["run"] for step in mutation_run.jobs()[job]["steps"] if step.get("name") == STEPS[job])
    command = script.partition("python -m scripts.ci_mutation ")[2].splitlines()[0].partition(" > ")[0]
    values = {"$BASES": "origin/dev", "$PARTS": "2", "$total": "2", "$PART": "0", "$part": "0"}
    for name, value in values.items():
        command = command.replace(name, value)
    return shlex.split(command)


class Selection:
    """Stands in for the selection step: each run writes the next log and ends with the next status."""

    def __init__(self, ends: list[tuple[int | None, str]]) -> None:
        self.ends = ends
        self.timeouts: list[float] = []
        self.leftovers: list[bool] = []

    def __call__(self, command: list[str], cwd: Path, timeout: float, log: Path) -> int | None:
        status, text = self.ends[len(self.timeouts)]
        self.timeouts.append(timeout)
        self.leftovers.append((cwd / "mutants").exists())
        (cwd / "mutants").mkdir(exist_ok=True)
        log.write_text(text)
        return status


def collect(root: Path, monkeypatch: pytest.MonkeyPatch, job: str, selection: Selection) -> int:
    (root / "scripts").mkdir()
    (root / "scripts/a.py").write_text("def f(value):\n    return value + 1\n")
    (root / ".mutation-selection.json").write_text('{"scripts/a.py": ["tests/test_a.py"]}')
    monkeypatch.chdir(root)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr("sys.argv", ["gate", *arguments(job)])
    monkeypatch.setattr(gate, "discover_changes", lambda *args: {"scripts/a.py": {2}})
    monkeypatch.setattr(gate, "branch_tests", lambda *args: ())
    revision = subprocess.CompletedProcess(["git"], 0, "abc\n", "")
    monkeypatch.setattr("scripts.ci_mutation.__main__.subprocess.run", lambda *args, **kwargs: revision)
    monkeypatch.setattr(runner, "prepare_workspace", lambda *args: None)
    monkeypatch.setattr(runner, "run_process", selection)
    return gate.main()


@pytest.mark.feature("mutation-statistics-part-retried-once")
@pytest.mark.parametrize("job", STEPS)
def test_a_part_that_dies_without_a_failing_test_runs_once_more_and_ends_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], job: str
) -> None:
    selection = Selection([(-11, CRASH), (0, "")])
    assert collect(tmp_path, monkeypatch, job, selection) == 0
    assert selection.leftovers == [False, False]
    assert 0 < selection.timeouts[1] <= selection.timeouts[0] <= 1080
    told = "Mutation statistics part 0 ended with exit -11 and named no failing test; running it once more: "
    assert f"::warning title=Mutation statistics part run again::{told}Segmentation fault\n" in capsys.readouterr().out
    assert [path.read_text() for path in tmp_path.glob(".mutation-gate*/**/run-died.log")] == [CRASH]


@pytest.mark.feature("mutation-statistics-part-retried-once")
@pytest.mark.parametrize("job", STEPS)
@pytest.mark.parametrize(
    ("ends", "reason"),
    [
        ([(1, CRASH), (1, CRASH)], "mutmut failed with exit 1; see "),
        ([(1, CRASH), (1, FAILING)], "mutmut failed with exit 1; failing tests: tests/test_a.py::test_x - "),
        ([(1, CRASH), (None, "")], "over budget"),
        ([(1, FAILING)], "mutmut failed with exit 1; failing tests: tests/test_a.py::test_x - "),
        ([(None, CRASH)], "over budget"),
    ],
    ids=["dies-again", "then-a-failing-test", "then-no-time", "failing-test", "time-limit"],
)
def test_a_part_that_fails_a_test_runs_out_of_time_or_dies_again_stays_red_and_names_its_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job: str,
    ends: list[tuple[int | None, str]],
    reason: str,
) -> None:
    selection = Selection(ends)
    assert collect(tmp_path, monkeypatch, job, selection) == 1
    assert len(selection.timeouts) == len(ends)
    [report] = tmp_path.glob(".mutation-gate*/**/report.json")
    [entry] = json.loads(report.read_text())["not_mutated"]
    assert entry["path"] == "scripts/a.py"
    assert entry["reason"].startswith(reason)


@pytest.mark.feature("mutation-statistics-part-retried-once")
def test_a_part_that_dies_silently_is_told_without_a_last_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert collect(tmp_path, monkeypatch, "mutation-stats", Selection([(-9, ""), (0, "")])) == 0
    assert "named no failing test; running it once more: no output\n" in capsys.readouterr().out


@pytest.mark.feature("mutation-statistics-part-retried-once")
@pytest.mark.parametrize("shared", [True, False], ids=["with-statistics", "alone"])
def test_a_mutation_shard_that_dies_is_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared: bool
) -> None:
    selection = Selection([(1, CRASH)])
    monkeypatch.setattr(runner, "run_process", selection)
    stats = SharedStats(tmp_path / "stats", "abc") if shared else None
    assert runner.run_selection(["run"], tmp_path, 1e12, stats, True) == 1
    assert len(selection.timeouts) == 1


@pytest.mark.feature("mutation-statistics-part-retried-once")
@pytest.mark.parametrize("job", STEPS)
@pytest.mark.parametrize(
    "ends", [[(1, CRASH), (1, FAILING), (0, "")], [(1, FAILING), (1, CRASH), (0, "")]], ids=["dies-first", "dies-later"]
)
def test_a_part_of_a_gate_that_dies_once_still_sets_its_failing_test_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, ends: list[tuple[int | None, str]]
) -> None:
    (tmp_path / kept.PLAN).write_text('{"rows": {}, "left": []}')
    selection = Selection(ends)
    assert collect(tmp_path, monkeypatch, job, selection) == 0
    assert len(selection.timeouts) == 3
    assert aside.recorded(tmp_path / ".mutation-stats/group-0") == ["tests/test_a.py::test_x"]


@pytest.mark.feature("mutation-statistics-part-retried-once")
def test_a_part_that_dies_as_its_time_ends_is_not_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    selection = Selection([(1, CRASH)])
    monkeypatch.setattr(runner, "run_process", selection)
    monkeypatch.setattr("scripts.ci_mutation.runner.time.monotonic", lambda: 10.0)
    stats = SharedStats(tmp_path / "stats", "abc", (0, 2))
    assert runner.run_selection(["run"], tmp_path, 10.0, stats, False) == 1
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "run-died.log").exists()


@pytest.mark.feature("mutation-statistics-part-retried-once")
@pytest.mark.parametrize("named", [[], [FAILING]], ids=["retries-a-failing-test", "retries-nothing"])
def test_the_live_check_fails_once_the_failing_tests_are_misread(
    monkeypatch: pytest.MonkeyPatch, named: list[str]
) -> None:
    assert fresh_proof.CHECKS["mutation-part-run-again"] is mutation_part_again.run_again
    assert mutation_part_again.run_again() is True
    monkeypatch.setattr(runner, "failing_tests", lambda log: named)
    assert mutation_part_again.run_again() is False
