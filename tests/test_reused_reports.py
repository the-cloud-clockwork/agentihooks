import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage import CoverageData

from scripts import dep_manifest, reused_coverage

ROOT = Path(__file__).resolve().parents[1]


def _carry_step() -> dict[str, Any]:
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text())["jobs"]["unit"]["steps"]
    [step] = [step for step in steps if step.get("name") == "Keep the reused tests' dev coverage"]
    return step


def _record(path: Path, arcs: dict[str, dict[str, list[tuple[int, int]]]]) -> None:
    data = CoverageData(basename=str(path))
    for context, files in arcs.items():
        data.set_context(context)
        data.add_arcs(files)
    data.write()


TWO_CHANGES = [
    "def changed():\n    return 2\n\n\ndef kept():\n    return 1\n",
    "def changed():\n    value = 3\n    return value\n\n\ndef kept():\n    return 1\n",
]
KEPT, CHANGED = "tests/test_a.py::kept", "tests/test_a.py::changed"
READS = {KEPT: "docs/kept.json", CHANGED: "docs/changed.json"}


class _Gates:
    """Gate runs of one shard in a row, each planned from the record of the one before."""

    def __init__(self, root: Path) -> None:
        self.root, self.workspace = root, root / "workspace"
        self.git = ["git", "-C", str(self.workspace), "-c", "user.name=t", "-c", "user.email=t@t"]
        self.workspace.mkdir()
        self.commits: list[str] = []
        self.records: list[dict[str, Any]] = []
        subprocess.run([*self.git, "init", "-q"], check=True)
        for name in ("__init__", "coverage_check", "dep_manifest", "reused_coverage"):
            self.write(f"scripts/{name}.py", (ROOT / "scripts" / f"{name}.py").read_text() if name[0] != "_" else "")

    def write(self, name: str, text: str) -> None:
        path = self.workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def artifact(self, number: int) -> Path:
        return self.root / f"runner-{number + 1}" / "dev-coverage"

    def run(self, files: dict[str, str], arcs: dict[str, list[tuple[int, int]]]) -> list[str]:
        """Commit the files, grade them as the unit job does with arcs for the tests that run, return the reused."""
        for name, text in files.items():
            self.write(name, text)
        subprocess.run([*self.git, "add", "."], check=True)
        subprocess.run([*self.git, "commit", "-qm", "head"], check=True)
        head = subprocess.run([*self.git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
        self.commits.append(head.stdout.strip())
        number, reused = len(self.commits), list[str]()
        if self.records:
            before = self.commits[-2]
            changed = dep_manifest.changes(self.workspace, before, "HEAD")
            reused = dep_manifest.plan(self.records[-1], changed, "1")["tests"]
            if reused:
                self.carry(number, before, reused)
        _record(self.workspace / ".coverage", {f"{test}|run": {"hooks/a.py": ran} for test, ran in arcs.items()})
        reports = [
            {"test": test, "files": [READS[test]], "escapes": False, "loaded": ["tests/test_a.py"]} for test in arcs
        ]
        (self.workspace / "dep-inputs").mkdir(exist_ok=True)
        (self.workspace / "dep-inputs" / f"{number}.jsonl").write_text("".join(f"{json.dumps(r)}\n" for r in reports))
        self.records.append(self.record(number))
        self.artifact(number).mkdir(parents=True)
        for name in (".coverage", "dep-inputs", "reused-coverage"):
            if (self.workspace / name).exists():
                shutil.move(self.workspace / name, self.artifact(number) / name)
        return reused

    def carry(self, number: int, before: str, reused: list[str]) -> None:
        (self.workspace / "reused.json").write_text(json.dumps({"tests": reused, "files": []}))
        env = {
            **os.environ,
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(self.root / f"runner-{number}"),
            "GITHUB_WORKSPACE": str(self.workspace),
            "GRADER": "HEAD",
            "COMMIT": before,
            "REPORTS": str(self.workspace / "dep-inputs"),
        }
        step = _carry_step()["run"]
        done = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", step], cwd=self.workspace, env=env, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stdout + done.stderr
        (self.workspace / "reused.json").unlink()

    def record(self, number: int) -> dict[str, Any]:
        part = self.root / f"part-{number}"
        part.mkdir()
        whole = CoverageData(basename=str(part / ".coverage"))
        for name in (".coverage", "reused-coverage/.coverage"):
            if (self.workspace / name).is_file():
                held = CoverageData(basename=str(self.workspace / name))
                held.read()
                whole.update(held)
        whole.write()
        identity = ["--commit", self.commits[-1], "--environment", "e"]
        build = ["build", "--partial", "--coverage", str(part / ".coverage"), "--root", str(self.workspace)]
        build += ["--inputs", str(self.workspace / "dep-inputs"), "--out", str(part / "manifest")]
        assert dep_manifest.main([*build, *identity, "--packed", str(part / "part.json")]) == 0
        merge = ["merge", "--parts", str(part), "--out", str(part / "merged"), "--packed", str(part / "packed")]
        assert dep_manifest.main([*merge, *identity]) == 0
        return dep_manifest.unpack(json.loads((part / "packed").read_text()))


def _three_gates(root: Path) -> tuple[_Gates, list[list[str]]]:
    gates = _Gates(root)
    kept, changed = [(-5, 6), (6, -5)], [(-1, 2), (2, 3), (3, -1)]
    reads = dict.fromkeys(READS.values(), "{}")
    reused = [
        gates.run({"hooks/a.py": TWO_CHANGES[0], **reads}, {KEPT: kept, CHANGED: [(-1, 2), (2, -1)]}),
        gates.run({"hooks/a.py": TWO_CHANGES[1]}, {CHANGED: changed}),
        gates.run({"docs/other.json": "{}"}, {}),
    ]
    return gates, reused


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_gates_in_a_row_keep_reusing_a_test_whose_inputs_never_changed(tmp_path: Path) -> None:
    gates, reused = _three_gates(tmp_path)
    assert reused == [[], [KEPT], [CHANGED, KEPT]]
    first, second, third = gates.records
    assert "carried" not in first
    assert second["carried"] == {gates.commits[0]: [KEPT]}
    assert third["carried"] == {gates.commits[0]: [KEPT], gates.commits[1]: [CHANGED]}
    assert third["loaded"] == {"tests/test_a.py": ["tests/test_a.py"]}
    for test in READS:
        assert third["tests"][test]["files"] == [READS[test]]
    assert third["lines"] == {KEPT: {"hooks/a.py": [7]}, CHANGED: {"hooks/a.py": [2, 3]}}


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_a_test_reused_twice_runs_again_once_a_file_it_read_or_a_function_it_ran_changes(tmp_path: Path) -> None:
    gates, _ = _three_gates(tmp_path)
    record = gates.records[-1]
    assert dep_manifest.invalidated(record, [(READS[KEPT], None, None)]) == ({KEPT}, None)
    old = TWO_CHANGES[1]
    changed: list[dep_manifest.Change] = [("hooks/a.py", old, old.replace("return 1", "return 4"))]
    assert dep_manifest.invalidated(record, changed) == ({KEPT}, None)


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_a_full_run_after_a_reuse_renews_every_report(tmp_path: Path) -> None:
    gates, _ = _three_gates(tmp_path)
    arcs = {KEPT: [(-6, 7), (7, -6)], CHANGED: [(-1, 2), (2, 3), (3, -1)]}
    assert gates.run({"pyproject.toml": "[project]\n"}, arcs) == []
    assert "carried" not in gates.records[-1]


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_a_reused_test_whose_earlier_report_is_gone_runs_again_in_the_next_gate(tmp_path: Path) -> None:
    gates = _Gates(tmp_path)
    gates.run({"hooks/a.py": TWO_CHANGES[0]}, {KEPT: [(-5, 6), (6, -5)], CHANGED: [(-1, 2), (2, -1)]})
    [report] = (gates.artifact(1) / "dep-inputs").iterdir()
    report.write_text("".join(f"{line}\n" for line in report.read_text().splitlines() if KEPT not in line))
    ran = {CHANGED: [(-1, 2), (2, 3), (3, -1)]}
    assert gates.run({"hooks/a.py": TWO_CHANGES[1]}, ran) == [KEPT]
    assert gates.records[-1]["loaded"] == {"tests/test_a.py": None}
    assert gates.run({"docs/other.json": "{}"}, {**ran, KEPT: [(-6, 7), (7, -6)]}) == []


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_the_unit_job_carries_reports_only_on_a_gate_run() -> None:
    step = _carry_step()
    assert step["env"]["REPORTS"] == (
        "${{ github.event_name == 'workflow_dispatch' && format('{0}/dep-inputs', github.workspace) || '' }}"
    )


@pytest.mark.feature("reused-tests-keep-their-reports")
def test_an_unusable_database_of_carried_coverage_fails_the_carry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    coverage = tmp_path / ".coverage"
    _record(coverage, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    earlier = tmp_path / "reused-coverage" / ".coverage"
    earlier.parent.mkdir()
    earlier.write_bytes(b"")
    (tmp_path / "reused.json").write_text(json.dumps({"tests": ["tests/test_a.py::one"], "files": []}))
    args = ["--coverage", str(coverage), "--commit", "HEAD", "--reused", str(tmp_path / "reused.json")]
    args += [
        "--out",
        str(tmp_path / "out"),
        "--captures",
        str(tmp_path / "none"),
        "--captures-out",
        str(tmp_path / "js"),
    ]
    assert reused_coverage.main(args) == 1
    assert "is unusable (missing tables arc" in capsys.readouterr().out
