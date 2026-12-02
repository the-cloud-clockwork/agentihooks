import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from coverage import CoverageData

REPOSITORY = "the-cloud-clockwork/agentihooks"
RUNS = (46814109366, 46773388367, 46766684302)


def _command(argv: list[str], root: Path) -> str:
    result = subprocess.run(argv, cwd=root, text=True, capture_output=True, check=False)
    if result.returncode:
        raise AssertionError(f"{argv}: {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout


def _download(run: int, name: str, folder: Path, root: Path) -> None:
    _command(["gh", "run", "download", str(run), "--repo", REPOSITORY, "--name", name, "--dir", str(folder)], root)


def _arcs(paths: list[Path]) -> dict[str, list[tuple[int, int]]]:
    merged: dict[str, set[tuple[int, int]]] = {}
    for path in paths:
        data = CoverageData(basename=str(path))
        data.read()
        for name in data.measured_files():
            merged.setdefault(name, set()).update(data.arcs(name) or [])
    return {name: sorted(arcs) for name, arcs in sorted(merged.items())}


@pytest.mark.xdist_group("coverage-carry-replay")
@pytest.mark.parametrize("run", RUNS)
def test_recorded_pull_request_carry_against_rerun(tmp_path: Path, run: int) -> None:
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    root = Path(__file__).resolve().parents[1]
    actions = f"repos/{REPOSITORY}/actions"
    metadata = json.loads(_command(["gh", "api", f"{actions}/runs/{run}"], root))
    plan_folder = tmp_path / "plan"
    _download(run, "reused-branch-3.12", plan_folder, root)
    _download(run, "reused-3.12", plan_folder / "deselected", root)
    _download(run, "sonar-report", plan_folder / "sonar", root)
    plan = plan_folder / "reused-branch.json"
    chosen = json.loads(plan.read_text())
    assert 0 < len(chosen["tests"]) <= 16
    scope = dict(line.split("=", 1) for line in (plan_folder / "sonar" / "sonar-scope.txt").read_text().splitlines())
    target = tmp_path / "target"
    _command(["git", "fetch", "--no-tags", "origin", scope["head"]], root)
    _command(["git", "worktree", "add", "--detach", str(target), scope["head"]], root)
    try:
        listed = json.loads(_command(["gh", "api", f"{actions}/runs/{run}/artifacts?per_page=100"], root))
        fresh = tmp_path / "fresh"
        for artifact in listed["artifacts"]:
            name = artifact["name"]
            if name.startswith("durations-3.12-") and name.endswith(f"-{metadata['run_attempt']}"):
                _download(run, name, fresh / name, root)
        databases = sorted(path for path in fresh.rglob(".coverage*") if path.is_file())
        assert databases
        baseline = tmp_path / "baseline"
        start = time.monotonic()
        carry_output = _command(
            [
                "python",
                "-m",
                "scripts.ci_branch_coverage",
                "--repository",
                REPOSITORY,
                "--plan",
                str(plan),
                "--deselected",
                str(plan_folder / "deselected" / "reused.json"),
                "--repo",
                str(target),
                "--out",
                str(baseline),
            ],
            root,
        )
        before = time.monotonic() - start
        carried = sorted(path for path in baseline.rglob(".coverage*") if path.is_file())
        expected = _arcs(databases + carried)
        report: dict[str, Any] = {
            "run": run,
            "head": scope["head"],
            "tests": chosen["tests"],
            "before_seconds": before,
            "carry_output": carry_output,
        }
        if any(baseline.rglob("capture-*.json")):
            raise AssertionError("This replay requires a Python-only reused set")
        start = time.monotonic()
        _command(
            [
                "python",
                "-m",
                "pytest",
                *chosen["tests"],
                "-n",
                "0",
                "-o",
                "addopts=",
                "--cov=hooks",
                "--cov=scripts",
                "--cov-report=",
                "--cov-context=test",
                f"--cov-config={target / '.github/coverage/coverage.ini'}",
            ],
            target,
        )
        after = time.monotonic() - start
        actual = _arcs(databases + [target / ".coverage"])
        changed = sorted(name for name in expected.keys() | actual.keys() if expected.get(name) != actual.get(name))
        report.update(after_seconds=after, equal=not changed, changed_files=changed, faster=after < before)
        destination = Path(os.environ["PROOF_REPORT_DIR"])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / f"coverage-carry-{run}.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))
        assert not changed, report
    finally:
        _command(["git", "worktree", "remove", "--force", str(target)], root)
