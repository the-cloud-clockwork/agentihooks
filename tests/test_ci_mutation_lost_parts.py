"""A lost statistics part costs a mutation run only the files one of its tests is selected for."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import aside, kept, lost, measured, merge, runner
from scripts.ci_mutation.arrival import main as arrival
from scripts.ci_mutation.stats import SharedStats, load_parts, lost_parts, stats_key, write_part, write_shared
from scripts.feature_checks import mutation_lost_part
from scripts.swarm import fresh_proof
from tests.test_ci_mutation_kept import Gate, gate, store

pytestmark = pytest.mark.unit

__all__ = ["gate", "store"]

SELECTED: dict[str, tuple[set[int], list[str]]] = {
    "scripts/a.py": ({2}, ["tests/test_a.py"]),
    "scripts/b.py": ({2}, ["tests/test_b.py::test_y"]),
}
DIVIDED = [["tests/test_b.py::test_y"], ["tests/test_a.py::test_x[1]"], ["tests/test_a.py::test_x[2]"]]
TRACED: dict[str, Any] = {
    "tests": {f"scripts.{name}.x_f": ["slow"] for name in "ab"},
    "durations": {"slow": 1.0},
    "cpu": 1.0,
}


def parts(folder: Path, key: str, arrived: list[int], divided: list[list[str]] | None = None) -> None:
    for index in arrived:
        write_part(
            folder / f"part-{index}.json", key, (index, 3), [TRACED], "s", DIVIDED if divided is None else divided
        )


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
@pytest.mark.parametrize(
    ("held", "entry", "found"),
    [
        ("tests/t.py", "tests/t.py", True),
        ("tests/t.py", "tests/t.py::test_x", True),
        ("tests/t.py", "tests/t.py::C::test_x[a::b]", True),
        ("tests/t.py::test_x[a]", "tests/t.py", True),
        ("tests/t.py::test_x[a::b]", "tests/t.py::test_x", True),
        ("tests/t.py::C::test_x", "tests/t.py::C", True),
        ("tests/t.py::test_x", "tests/t.py::test_x[a]", True),
        ("tests/t.py::test_x[a]", "tests/t.py::test_x[b]", False),
        ("tests/t.py::test_x", "tests/t.py::test_x_more", False),
        ("tests/t.py::test_x_more", "tests/t.py::test_x", False),
        ("tests/t.py", "tests/u.py", False),
    ],
)
def test_a_lost_part_reaches_an_entry_that_holds_or_lies_in_one_of_its_tests(
    held: str, entry: str, found: bool
) -> None:
    assert lost.reaching({4: [held], 7: ["tests/z.py"]}, [entry, "tests/other.py"]) == ([4] if found else [])


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_the_parts_that_arrived_tell_what_the_lost_ones_held_and_load_without_them(tmp_path: Path) -> None:
    parts(tmp_path, "k", [0, 2])
    assert lost_parts(tmp_path) == {1: DIVIDED[1]}
    assert load_parts(tmp_path, "k", lost_parts(tmp_path)) == ([TRACED, TRACED], "")
    refusal = "mutation stats missing: found parts [0, 2] of [3]"
    assert load_parts(tmp_path, "k") == ([], refusal)
    assert load_parts(tmp_path, "k", [0]) == ([], refusal)


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_no_part_and_every_part_leave_none_lost(tmp_path: Path) -> None:
    assert lost_parts(tmp_path / "absent") == {}
    parts(tmp_path, "k", [0, 1, 2])
    assert lost_parts(tmp_path) == {}


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_part_that_does_not_tell_the_division_keeps_a_lost_one_refused(tmp_path: Path) -> None:
    parts(tmp_path, "k", [0, 1], [])
    assert lost_parts(tmp_path) == {}
    assert load_parts(tmp_path, "k", lost_parts(tmp_path))[1].startswith("mutation stats missing")


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_shard_takes_the_parts_the_plan_went_without_and_refuses_a_further_gap(tmp_path: Path) -> None:
    folder = tmp_path / "stats/group-0"
    parts(folder, "k", [0, 2])
    (tmp_path / "stats/plan.json").write_text(json.dumps({"lost_parts": [1]}))
    assert write_shared(folder, "k", tmp_path / "shared.json", lost.planned(tmp_path / "stats")) == ""
    assert json.loads((tmp_path / "shared.json").read_text()) == [TRACED, TRACED]
    (folder / "part-2.json").unlink()
    refusal = write_shared(folder, "k", tmp_path / "again.json", lost.planned(tmp_path / "stats"))
    assert refusal == "mutation stats missing: found parts [0] of [3]"
    assert not (tmp_path / "again.json").exists()
    assert lost.planned(tmp_path) == []


def refined(root: Path, monkeypatch: pytest.MonkeyPatch, arrived: list[int], failing: list[str]) -> dict[str, Any]:
    monkeypatch.chdir(root)
    monkeypatch.setattr("mutmut.configuration._config", None)
    (root / "scripts").mkdir()
    (root / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    for path in SELECTED:
        (root / path).write_text("def f(value):\n    return value + 1\n")
    stats = SharedStats(root / "stats", "head")
    parts(stats.group(0).folder, stats_key("head", SELECTED), arrived)
    aside.record(stats.group(0).folder, 0).write_text(json.dumps(failing))
    return measured.refine_plan(root, SELECTED, stats)


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_the_measured_plan_leaves_out_only_the_files_a_lost_part_held_a_test_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = refined(tmp_path, monkeypatch, [0], [])
    held = {name.rpartition(".")[0]: found == [] for name, found in plan["assignments"].items()}
    assert held == {"scripts.a": True, "scripts.b": False}
    assert {name.rpartition(".")[0] for name in plan["costs"]} == {"scripts.b"}
    assert (plan["lost"], plan["lost_parts"]) == ({"scripts.a": [1, 2]}, [1, 2])
    assert "failing" not in plan
    assert "Mutation files not graded::" in capsys.readouterr().out


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_plan_with_every_part_names_no_lost_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not {"lost", "lost_parts", "failing"} & refined(tmp_path, monkeypatch, [0, 1, 2], []).keys()


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_plan_with_no_file_left_is_refused_with_both_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    told = r"no file is left to grade: .*test_y.*no statistics from gate-mutation-stats \(1\)"
    with pytest.raises(ValueError, match=told):
        refined(tmp_path, monkeypatch, [0, 2], ["tests/test_b.py::test_y"])


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
@pytest.mark.parametrize("arrived", [[0, 1, 2], [0]])
def test_the_refinement_hands_the_lost_parts_to_the_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arrived: list[int]
) -> None:
    plan = refined(tmp_path, monkeypatch, arrived, [])
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "base", "--stats", str(tmp_path / "stats")])
    monkeypatch.setattr(measured, "discover_changes", lambda *args: {})
    monkeypatch.setattr(measured.subprocess, "check_output", lambda *args, **kwargs: "head\n")
    monkeypatch.setattr(measured, "refine_plan", lambda *args: plan)
    assert measured.main() == 0
    assert ("lost=[1, 2]\n" in output.read_text()) is (len(arrived) == 1)
    assert ("lost=" in output.read_text()) is (len(arrived) == 1)


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_the_report_names_the_lost_job_and_the_graded_files_and_stays_red(
    gate: Gate, capsys: pytest.CaptureFixture[str]
) -> None:
    (gate.root / "stats").mkdir()
    names = [name for path in gate.changes for name in gate.names(path)]
    held = {name: [] if name.startswith("scripts.b.") else 0 for name in names}
    costs = {name: 1.0 for name in names if not name.startswith("scripts.b.")}
    shard_plan = {
        "assignments": held,
        "costs": costs,
        "lost": {"scripts.b": [1, 7]},
        "lost_parts": [1, 7],
        "splits": {},
    }
    (gate.root / "stats/plan.json").write_text(json.dumps(shard_plan))
    report = gate.run(shards=1)
    told = "no statistics from gate-mutation-stats (1), gate-mutation-stats (7)"
    assert report["not_mutated"] == [{"path": "scripts/b.py", "reason": told}]
    assert (gate.code, report["failed"]) == (1, True)
    printed = capsys.readouterr().out
    assert "Mutation files graded beside those left out: scripts/a.py, scripts/c.py\n" in printed
    stored = json.loads((gate.root / "gate-1/kept.json").read_text())
    assert {entry["path"] for entry in stored.values()} == {"scripts/a.py", "scripts/c.py"}
    assert runner.named_by_plan(SharedStats(gate.root / "stats", "head")) == {"scripts.b": told}


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_merge_that_graded_every_file_names_none(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shard = tmp_path / "mutation-report-0"
    shard.mkdir()
    entry = {"path": "a.py", "counts": {"killed": 1}, "failures": [], "untouched_survivors": [], "cleared": []}
    report = {"files": [entry], "not_mutated": [], "failed": False, "shard": {"expected": 1, "graded": 1}}
    (shard / "report.json").write_text(json.dumps(report))
    assert merge.main([str(tmp_path), "--shards", "1", "--output", str(tmp_path / "out")]) == 0
    assert "graded beside" not in capsys.readouterr().out


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_the_arrival_check_expects_no_part_the_plan_went_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    (tmp_path / "collected-0").touch()
    assert arrival([str(tmp_path), "[0, 1]", "--required", "--lost", "[1]"]) == 0
    assert "1 of 1; the plan went without gate-mutation-stats (1)" in capsys.readouterr().out
    assert arrival([str(tmp_path), "[0, 1, 2]", "--required", "--lost", "[1]"]) == 1
    assert "no part from gate-mutation-stats (2) reached" in capsys.readouterr().out


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_the_fresh_session_check_fails_on_a_run_that_refuses_or_grades_all(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["mutation-lost-part"] is mutation_lost_part.graded
    assert mutation_lost_part.graded() is True
    monkeypatch.setattr(lost, "reaching", lambda *args: [])
    assert mutation_lost_part.graded() is False


@pytest.mark.feature("mutation-run-grades-beside-lost-statistics")
def test_a_module_name_is_what_the_plan_and_the_report_share() -> None:
    assert [kept.module(path) for path in SELECTED] == ["scripts.a", "scripts.b"]
