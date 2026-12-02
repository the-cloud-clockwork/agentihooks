import json
import os
import re
import shutil
import subprocess
import sys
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


def _prepare(target: Path, plan: Path, deselected: Path, baseline: Path | None) -> None:
    from scripts import ci_branch_coverage, reused_coverage

    if baseline is not None:
        exec(compile(baseline.read_text(), str(baseline), "exec"), reused_coverage.__dict__)
    started = time.monotonic()
    assert (
        ci_branch_coverage.main(
            [
                "--repository",
                REPOSITORY,
                "--plan",
                str(plan),
                "--deselected",
                str(deselected),
                "--repo",
                str(target),
                "--out",
                str(target / ".coverage-shards"),
            ]
        )
        == 0
    )
    carried = time.monotonic()
    shards = sorted((target / ".coverage-shards").glob("coverage-3.12-*"))
    _command(["bash", ".github/coverage/combine.sh", "--downloaded", str(len(shards))], target)
    print(json.dumps({"carry_seconds": carried - started, "merge_seconds": time.monotonic() - carried}))


def _accepted(report: dict[str, Any]) -> None:
    assert report["equal"], report
    assert report["after_seconds"] < report["before_seconds"], report


@pytest.mark.feature("small-reuse-compact-coverage")
@pytest.mark.parametrize("equal,before,after", [(False, 2.0, 1.0), (True, 1.0, 2.0), (True, 1.0, 1.0)])
def test_coverage_carry_acceptance_rejects_loss_or_no_improvement(equal: bool, before: float, after: float) -> None:
    with pytest.raises(AssertionError):
        _accepted({"equal": equal, "before_seconds": before, "after_seconds": after})


@pytest.mark.xdist_group("coverage-carry-replay")
@pytest.mark.parametrize("run", RUNS)
def test_recorded_pull_request_carry_against_rerun(tmp_path: Path, run: int) -> None:
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    root = Path(__file__).resolve().parents[1]
    actions = f"repos/{REPOSITORY}/actions"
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
        latest: dict[int, tuple[int, Path]] = {}
        for artifact in listed["artifacts"]:
            match = re.fullmatch(r"durations-3\.12-(\d+)-(\d+)", artifact["name"])
            if match is None:
                continue
            leg, attempt = map(int, match.groups())
            if leg in latest and attempt <= latest[leg][0]:
                continue
            folder = fresh / artifact["name"]
            _download(run, artifact["name"], folder, root)
            latest[leg] = (attempt, folder)
        assert latest
        template = tmp_path / "shards"
        for leg, (_, folder) in latest.items():
            assert (folder / ".coverage").is_file(), folder
            shutil.copytree(folder, template / f"coverage-3.12-{leg}")
        assert set(latest) == set(range(1, len(latest) + 1))
        baseline = tmp_path / "baseline.py"
        baseline.write_text(_command(["git", "show", "d90d56fc06fa:scripts/reused_coverage.py"], root))
        clock = tmp_path / "clock"
        clock.mkdir()
        (clock / "sitecustomize.py").write_text(
            "import coverage.xmlreport\nfrom types import SimpleNamespace\n"
            "coverage.xmlreport.time = SimpleNamespace(time=lambda: 1700000000)\n"
        )
        outputs: dict[str, dict[str, Any]] = {}
        report: dict[str, Any] = {"run": run, "head": scope["head"], "tests": chosen["tests"], "shards": len(latest)}
        for mode in ("before", "after"):
            destination = target / ".coverage-shards"
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(template, destination)
            for name in (".coverage", "coverage.xml", "lcov.info"):
                (target / name).unlink(missing_ok=True)
            command = [
                sys.executable,
                "-m",
                "tests.coverage_carry_replay",
                str(target),
                str(plan),
                str(plan_folder / "deselected" / "reused.json"),
                str(baseline) if mode == "before" else "",
            ]
            previous = os.environ.get("PYTHONPATH", "")
            environment = dict(
                os.environ, PYTHONPATH=os.pathsep.join((str(clock), str(root), previous)), SCOPE="selected"
            )
            started = time.monotonic()
            result = subprocess.run(command, cwd=root, env=environment, text=True, capture_output=True, check=False)
            elapsed = time.monotonic() - started
            assert result.returncode == 0, result.stdout + result.stderr
            saved = Path(os.environ["PROOF_REPORT_DIR"]) / f"coverage-carry-{run}-{mode}"
            saved.mkdir(parents=True, exist_ok=True)
            for name in ("coverage.xml", "lcov.info"):
                shutil.copyfile(target / name, saved / name)
            data = CoverageData(basename=str(target / ".coverage"))
            data.read()
            outputs[mode] = {
                "xml": (target / "coverage.xml").read_bytes(),
                "lcov": (target / "lcov.info").read_bytes(),
                "arcs": _arcs([target / ".coverage"]),
                "lines": {name: sorted(data.lines(name) or []) for name in sorted(data.measured_files())},
            }
            report[f"{mode}_seconds"] = elapsed
            report[f"{mode}_output"] = result.stdout
        report["equal"] = outputs["before"] == outputs["after"]
        report["equal_parts"] = {key: outputs["before"][key] == outputs["after"][key] for key in outputs["before"]}
        report["faster"] = report["after_seconds"] < report["before_seconds"]
        report["command"] = "python -m tests.coverage_carry_replay TARGET PLAN DESELECTED BASELINE_OR_EMPTY"
        destination = Path(os.environ["PROOF_REPORT_DIR"])
        (destination / f"coverage-carry-{run}.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report))
        _accepted(report)
    finally:
        _command(["git", "worktree", "remove", "--force", str(target)], root)


if __name__ == "__main__":
    _prepare(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]) if sys.argv[4] else None)
