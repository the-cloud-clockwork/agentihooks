"""A test that fails on the code as it is costs a mutation gate only the files it is selected for."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_mutation import aside, kept, measured, probed, runner, selection
from scripts.ci_mutation.stats import SharedStats, stats_key, write_part
from tests.test_ci_mutation_file_shards import early_plan
from tests.test_ci_mutation_kept import Gate, gate, store

pytestmark = pytest.mark.unit

__all__ = ["gate", "store"]

FAILING = "tests/test_a.py::test_x[0-a b]"
OTHER = "tests/test_b.py::test_y"
SELECTED: dict[str, tuple[set[int], list[str]]] = {
    "scripts/a.py": ({2}, ["tests/test_a.py"]),
    "scripts/b.py": ({2}, ["tests/test_b.py::test_y"]),
}


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_each_new_failing_test_is_left_out_of_the_next_run_and_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    logs = [[f"{FAILING} - assert 1 == 2"], [f"{OTHER} - KeyError: 1"]]
    runs: list[list[str]] = []

    def run(without: list[str]) -> int:
        runs.append(without)
        return int(len(runs) < 3)

    target = tmp_path / "group-0/aside-1.json"
    assert aside.run_without_failing(run, lambda: logs[len(runs) - 1], target) == 0
    assert runs == [[], [FAILING], [FAILING, OTHER]]
    assert aside.recorded(tmp_path / "group-0") == [FAILING, OTHER]
    assert f"{FAILING} - assert 1 == 2; {OTHER} - KeyError: 1" in capsys.readouterr().out


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
@pytest.mark.parametrize(
    ("statuses", "logs", "expected"),
    [
        ([0], [[]], 0),
        ([1], [[]], 1),
        ([1, 1], [[FAILING], [FAILING]], 1),
        ([1, None], [[FAILING], []], None),
    ],
    ids=["passes", "names-no-test", "still-fails", "over-budget"],
)
def test_a_part_that_passes_or_names_no_new_test_keeps_its_status_and_records_nothing(
    tmp_path: Path, statuses: list[int | None], logs: list[list[str]], expected: int | None
) -> None:
    runs: list[list[str]] = []

    def run(without: list[str]) -> int | None:
        runs.append(without)
        return statuses[len(runs) - 1]

    assert aside.run_without_failing(run, lambda: logs[len(runs) - 1], tmp_path / "aside-0.json") == expected
    assert len(runs) == len(statuses)
    assert aside.recorded(tmp_path) == []


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
@pytest.mark.parametrize(
    ("planned", "parts", "again"), [(True, 2, True), (False, 2, False), (True, 1, False)], ids=["gate", "branch", "one"]
)
def test_only_a_part_of_a_gate_that_keeps_results_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, planned: bool, parts: int, again: bool
) -> None:
    commands: list[list[str]] = []

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int:
        commands.append(command)
        (cwd / "mutants").mkdir()
        log.write_text(f"FAILED {FAILING} - assert 1 == 2\n" if len(commands) == 1 else "")
        return int(len(commands) == 1)

    def prepare(root: Path, work: Path, paths: list[str], tests: list[str]) -> None:
        work.mkdir()

    monkeypatch.setattr(runner, "prepare_workspace", prepare)
    monkeypatch.setattr(runner, "run_process", process)
    if planned:
        (tmp_path / kept.PLAN).write_text("{}")
    stats = SharedStats(tmp_path / "stats", "head", (0, parts))
    rows, refused = runner.mutate_files(tmp_path, tmp_path / "work", SELECTED, 1e12, (0, 1), stats)
    tail = ["collect", str(tmp_path / "stats/part-0.json"), stats_key("head", SELECTED), "0", str(parts)]
    assert commands[0][:3] == [sys.executable, "-m", "scripts.ci_mutation.selection"]
    assert [command[6:] for command in commands] == [tail, [*tail, FAILING]][: 1 + again]
    assert aside.recorded(stats.folder) == ([FAILING] if again else [])
    if again:
        assert (rows, refused) == ({"scripts/a.py": [], "scripts/b.py": []}, "")
    else:
        assert (rows, refused.startswith(f"mutmut failed with exit 1; failing tests: {FAILING} - ")) == ({}, True)


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_a_part_divides_the_tests_as_every_part_does_and_then_leaves_the_failing_one_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, list[str]] = {}
    test_runner = SimpleNamespace(_pytest_add_cli_args=["-q"])

    def entries(root: Path, engine: Any, files: list[str], workers: int) -> list[str]:
        seen["divided"] = list(engine._pytest_add_cli_args)
        return files

    def collect(engine: Any, tests: Any, *rest: object) -> list[dict[str, Any]]:
        seen["run"] = list(tests._pytest_add_cli_args)
        return []

    monkeypatch.setattr(selection, "split_entries", entries)
    monkeypatch.setattr(selection, "split_files", lambda root, files, total: [files, []])
    monkeypatch.setattr(selection, "collect_file_stats", collect)
    config = SimpleNamespace(source_paths=[Path("scripts")], pytest_add_cli_args_test_selection=["tests/test_a.py"])
    engine = SimpleNamespace(
        Config=SimpleNamespace(get=lambda: config),
        SourceFileMutationData=lambda path: SimpleNamespace(load=lambda: None, exit_code_by_key={"mutant": None}),
    )
    stats = (str(tmp_path / "part-0.json"), "key", "0", "2", FAILING)
    with pytest.raises(SystemExit) as done:
        selection.load_or_collect_stats(engine, test_runner, ["scripts/a.py"], "collect", stats)
    assert done.value.code == 0
    assert seen == {"divided": ["-q"], "run": ["-q", f"--deselect={FAILING}"]}


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
@pytest.mark.parametrize(
    ("entry", "reached"),
    [
        ("tests/test_p.py", True),
        ("tests/test_p.py::test_parse", True),
        ("tests/test_p.py::test_parse[a - b]", True),
        ("tests/test_p.py::test_parse_error", True),
        ("tests/test_p.py::test_other", False),
        ("tests/test_q.py", False),
    ],
)
def test_a_file_is_reached_by_every_test_the_deselection_takes_from_it(entry: str, reached: bool) -> None:
    for failing in ("tests/test_p.py::test_parse", "tests/test_p.py::test_parse[a"):
        whole = failing.endswith("parse")
        expected = reached and (whole or entry != "tests/test_p.py::test_parse_error")
        assert aside.reaching([failing], [entry]) == ([failing] if expected else [])


def refined(root: Path, monkeypatch: pytest.MonkeyPatch, failing: list[str]) -> dict[str, Any]:
    monkeypatch.chdir(root)
    monkeypatch.setattr("mutmut.configuration._config", None)
    (root / "scripts").mkdir()
    (root / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    (root / kept.PLAN).write_text("{}")
    for path in SELECTED:
        (root / path).write_text("def f(value):\n    return value + 1\n")
    stats = SharedStats(root / "stats", "head")
    traced = {"tests": {f"scripts.{name}.x_f": ["slow"] for name in "ab"}, "durations": {"slow": 1.0}}
    folder = stats.group(0).folder
    write_part(folder / "part-0.json", stats_key("head", SELECTED), (0, 1), [traced])
    aside.record(folder, 0).write_text(json.dumps(failing))
    return measured.refine_plan(root, SELECTED, stats)


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_the_measured_plan_assigns_no_mutant_of_a_file_whose_selected_test_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = refined(tmp_path, monkeypatch, [FAILING])
    held = {name: found == [] for name, found in plan["assignments"].items()}
    assert plan["failing"] == {"scripts.a": [FAILING]}
    assert {name.rpartition(".")[0]: idle for name, idle in held.items()} == {"scripts.a": True, "scripts.b": False}
    assert {name.rpartition(".")[0] for name in plan["costs"]} == {"scripts.b"}
    assert "A selected test fails: scripts.a\n" in capsys.readouterr().out


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_a_plan_whose_every_file_selects_a_failing_test_is_refused_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match=r"no file is left to grade: .*test_x.*test_y"):
        refined(tmp_path, monkeypatch, [FAILING, OTHER])


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_a_file_set_aside_stays_unassigned_after_the_early_stage_and_after_files_are_left() -> None:
    costs = {"scripts.a.x_f__mutmut_1": 9000.0, "scripts.b.x_f__mutmut_1": 10.0}
    early = early_plan(costs, {}, [], 0.0)
    early["assignments"]["scripts.c.x_f__mutmut_1"] = []
    early["failing"] = {"scripts.c": [FAILING]}
    fitted = probed.fitted_plan(early, 1080)
    assert fitted["left"] == ["scripts.a"]
    assert fitted["failing"] == early["failing"]
    idle = {name for name, held in fitted["assignments"].items() if held == []}
    assert idle == {"scripts.a.x_f__mutmut_1", "scripts.c.x_f__mutmut_1"}


@pytest.mark.feature("mutation-gate-sets-failing-tests-aside")
def test_the_report_names_the_file_with_its_failing_test_and_grades_the_others(gate: Gate) -> None:
    (gate.root / "stats").mkdir()
    names = [name for path in gate.changes for name in gate.names(path)]
    held = {name: [] if name.startswith("scripts.b.") else 0 for name in names}
    costs = {name: 1.0 for name in names if not name.startswith("scripts.b.")}
    shard_plan = {"assignments": held, "costs": costs, "failing": {"scripts.b": [OTHER]}, "splits": {}}
    (gate.root / "stats/plan.json").write_text(json.dumps(shard_plan))
    report = gate.run(shards=1)
    told = f"a selected test fails on the code as it is: {OTHER}"
    assert report["not_mutated"] == [{"path": "scripts/b.py", "reason": told}]
    assert (gate.code, sorted(entry["path"] for entry in report["files"])) == (1, ["scripts/a.py", "scripts/c.py"])
