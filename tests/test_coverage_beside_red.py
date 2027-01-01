"""The coverage ratchet beside a red unit shard: proven losses are named, the rest is not judged, nothing passes."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import coverage_beside_red
from scripts.swarm.lab_start_check import CannotTell
from tests import coverage_ratchet as ratchet
from tests import coverage_summary
from tests.swarm.hold_discovery import tracked

pytestmark = [pytest.mark.unit, pytest.mark.timeout(30, method="signal")]

ROOT = Path(__file__).resolve().parents[1]

SOURCE = "def f(x):\n    if x:\n        return 1\n    return 2\n"
PATH = "hooks/a.py"
GREEN, RED, GONE = "tests/test_a.py::test_green", "tests/test_a.py::test_red", "tests/test_a.py::test_gone"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, separators=(",", ":")))


class Gate:
    """A graded head of two shards, shard 2 red, against a base that ran lines 1 to 4 of one module."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.repo = folder, folder / "repo"
        (self.repo / "hooks").mkdir(parents=True)
        (self.repo / PATH).write_text(SOURCE)
        _git(self.repo, "init", "-q")
        _git(self.repo, "add", ".")
        _git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.base = _git(self.repo, "rev-parse", "HEAD")
        measured = ratchet.Measurement(self.base, {PATH: {1, 2, 3, 4}}, lambda path: SOURCE if path == PATH else None)
        monkeypatch.setattr(ratchet, "_cpus", lambda: 1)
        monkeypatch.setattr(ratchet, "_cached_runs", lambda *args: iter([measured]))
        monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
        self.summary("executed-lines-3.12-1", [1, 2])
        self.durations(1, GREEN)
        self.durations(2, RED)

    def summary(self, artifact: str, lines: list[int]) -> None:
        folder = self.folder / ("reports" if artifact.startswith("red-") else "summaries")
        _write(folder / artifact / coverage_summary.NAME, {".coverage": {PATH: lines}})

    def durations(self, shard: int, *tests: str) -> None:
        _write(self.folder / f"reports/durations-3.12-{shard}/durations.json", dict.fromkeys(tests, 1.0))

    def record(self, lines: dict[str, list[int]], commit: str = "") -> None:
        spans = [[PATH, found] for found in lines.values()]
        tests = {test: [index] for index, test in enumerate(lines)}
        value = {"version": 2, "commit": commit or self.base, "tests": {}, "lines": tests, "spans": spans}
        _write(self.folder / "packed.json", value)

    def grade(self, shards: int = 2) -> tuple[int, list[str]]:
        arguments = {
            "--base": self.base,
            "--head": self.repo,
            "--shards": shards,
            "--head-summaries": self.folder / "summaries",
            "--out": self.folder / "out",
            "--base-baseline": "fixture.json",
            "--beside-red": self.folder / "reports",
            "--base-record": self.folder / "packed.json",
        }
        status = ratchet.main([str(word) for pair in arguments.items() for word in pair])
        return status, (self.folder / "out/report.txt").read_text().splitlines()

    def lost(self, line: int) -> str:
        return f"{PATH}:{line} ran on base {self.base} and no head test runs it"

    def red(self, line: int) -> str:
        return f"{PATH}:{line} not judged: a test of the red shards 2 ran it on base {self.base}"

    def unrecorded(self, line: int) -> str:
        return f"{PATH}:{line} not judged: base {self.base} recorded no test that ran it"


@pytest.fixture
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Gate:
    return Gate(tmp_path, monkeypatch)


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_line_only_a_deleted_test_ran_is_named_beside_a_line_the_red_shard_ran(
    gate: Gate, capsys: pytest.CaptureFixture[str]
) -> None:
    gate.record({GREEN: [1, 2], GONE: [3], RED: [4]})
    status, report = gate.grade()
    out = capsys.readouterr().out
    assert status == 1
    assert gate.lost(3) in report and gate.red(4) in report
    assert gate.lost(4) not in report
    assert "::error::1 lines the base ran are no longer run by any head test" in out
    assert "::warning::1 lines are not judged beside the red shards 2" in out


def test_every_red_shard_is_named_beside_the_lines_not_judged(gate: Gate, capsys: pytest.CaptureFixture[str]) -> None:
    gate.record({GREEN: [1, 2], GONE: [3], RED: [4]})
    gate.durations(3, "tests/test_b.py::test_red")
    status, _ = gate.grade(shards=3)
    assert status == 1
    assert (
        "::warning::1 lines are not judged beside the red shards 2, 3; the coverage-ratchet report lists them.\n"
        in (capsys.readouterr().out)
    )


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_line_a_red_shard_test_and_a_green_test_ran_is_not_judged(gate: Gate) -> None:
    gate.record({GREEN: [1, 2, 3], RED: [3], GONE: [4]})
    _, report = gate.grade()
    assert gate.red(3) in report and gate.lost(3) not in report
    assert gate.lost(4) in report


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_line_no_recorded_test_ran_is_not_judged(gate: Gate) -> None:
    gate.record({GREEN: [1, 2], GONE: [3]})
    _, report = gate.grade()
    assert gate.unrecorded(4) in report and gate.lost(4) not in report
    assert gate.lost(3) in report


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_the_lines_the_passed_tests_of_the_red_shard_ran_are_not_lost(
    gate: Gate, capsys: pytest.CaptureFixture[str]
) -> None:
    gate.record({GREEN: [1, 2], RED: [3, 4]})
    gate.summary("red-executed-lines-3.12-2", [3, 4])
    status, report = gate.grade()
    assert status == 1
    assert not [line for line in report if "not judged" in line or "no head test runs it" in line]
    assert (
        "::error::No lost line is proven beside the red shards 2 and 0 lines are not judged." in capsys.readouterr().out
    )


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_red_shard_that_listed_no_test_leaves_every_unreported_test_not_judged(gate: Gate) -> None:
    gate.record({GREEN: [1, 2, 3], GONE: [4]})
    (gate.folder / "reports/durations-3.12-2/durations.json").unlink()
    _, report = gate.grade()
    assert gate.lost(3) in report
    assert gate.red(4) in report


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
@pytest.mark.parametrize("commit", ["", "0" * 40], ids=["missing", "other-commit"])
def test_without_the_record_of_the_base_no_lost_line_is_named(gate: Gate, commit: str) -> None:
    if commit:
        gate.record({GONE: [3, 4]}, commit)
    status, report = gate.grade()
    assert status == 1
    assert gate.unrecorded(3) in report and gate.unrecorded(4) in report
    assert not [line for line in report if "no head test runs it" in line]


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_run_where_every_shard_has_its_summary_still_never_passes_beside_a_red_unit(gate: Gate) -> None:
    gate.record({GREEN: [1, 2], RED: [3, 4]})
    gate.summary("executed-lines-3.12-2", [3, 4])
    status, report = gate.grade()
    assert status == 1
    assert not [line for line in report if "not judged" in line]


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_a_run_without_any_executed_lines_cannot_be_graded(gate: Gate, capsys: pytest.CaptureFixture[str]) -> None:
    (gate.folder / "summaries/executed-lines-3.12-1" / coverage_summary.NAME).unlink()
    (gate.folder / "out").mkdir()
    (gate.folder / "out/report.txt").write_text("")
    status, _ = gate.grade()
    assert status == 1
    assert "::error::The coverage ratchet cannot grade: head shard coverage missing: " in capsys.readouterr().out


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
@pytest.mark.parametrize(
    ("kept", "broken"),
    [
        ("return lambda test: test in mine", "return lambda test: False and test in mine"),
        ("return int(bool(lost or args.beside_red))", "return 0"),
    ],
    ids=["red-shard-forgotten", "passes-beside-red"],
)
def test_the_fresh_session_check_fails_once_the_repair_is_gone(tmp_path: Path, kept: str, broken: str) -> None:
    (tmp_path / "tests").mkdir()
    changed = 0
    plain = tracked(ROOT / "tests", ROOT)
    for module in [plain / "__init__.py", *plain.glob("coverage_*.py")]:
        text = module.read_text()
        changed += kept in text
        (tmp_path / "tests" / module.name).write_text(text.replace(kept, broken))
    assert changed == 1
    assert coverage_beside_red.named()
    assert not coverage_beside_red.named(tmp_path)


@pytest.mark.feature("coverage-ratchet-names-lost-lines-beside-a-red-shard")
def test_the_fresh_session_check_cannot_tell_without_the_tests_folder(tmp_path: Path) -> None:
    with pytest.raises(CannotTell):
        coverage_beside_red.named(tmp_path)
