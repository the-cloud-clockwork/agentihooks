import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.contracts.ci_tiers.test_workflow import enabled

ROOT = Path(__file__).resolve().parents[1]
COLLECT = "Collect one stats part for every mutation shard"
pytestmark = pytest.mark.unit


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def _run(tmp_path: Path, script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_OUTPUT": str(tmp_path / "outputs"), **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _outputs(tmp_path: Path) -> str:
    outputs = tmp_path / "outputs"
    return outputs.read_text() if outputs.exists() else ""


def _report(tmp_path: Path, report: str | None) -> subprocess.CompletedProcess[str]:
    if report is not None:
        (tmp_path / ".mutation-gate").mkdir()
        (tmp_path / ".mutation-gate/report.json").write_text(report)
    step = next(step for step in _jobs()["mutation-stats"]["steps"] if step.get("id") == "baseline")
    return _run(tmp_path, step["run"], {})


@pytest.mark.feature("mutation-stats-baseline-cancel")
def test_a_definitive_baseline_failure_in_a_statistics_part_is_reported(tmp_path: Path) -> None:
    result = _report(tmp_path, '{"failing_tests": ["tests/test_sample.py::test_baseline"], "failed": true}')
    assert result.returncode == 0, result.stdout + result.stderr
    assert _outputs(tmp_path) == "baseline_failed=true\n"


@pytest.mark.parametrize("report", ['{"failed": true}', '{"failing_tests": [], "failed": true}', None])
@pytest.mark.feature("mutation-stats-baseline-cancel")
def test_other_statistics_failures_report_no_baseline_verdict(tmp_path: Path, report: str | None) -> None:
    result = _report(tmp_path, report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _outputs(tmp_path) == ""


@pytest.mark.feature("mutation-stats-baseline-cancel")
def test_only_a_failed_part_reports_after_its_evidence_through_an_output_a_passing_part_cannot_erase() -> None:
    stats = _jobs()["mutation-stats"]
    names = [step.get("name") for step in stats["steps"]]
    verdict = next(step for step in stats["steps"] if step.get("id") == "baseline")
    assert stats["outputs"] == {"baseline_failed": "${{ steps.baseline.outputs.baseline_failed }}"}
    assert verdict["if"] == "failure()"
    assert set(verdict) == {"name", "id", "if", "run"}
    assert (
        names.index(COLLECT)
        < names.index("Upload stats evidence")
        < names.index(verdict["name"])
        < names.index("Mutate the only shard in the statistics job")
    )
    assert "permissions" not in stats


@pytest.mark.parametrize(
    ("event", "plan", "stats", "cancels"),
    [
        ("pull_request", ("success", ""), ("failure", "true"), True),
        ("pull_request", ("failure", "true"), ("skipped", ""), True),
        ("pull_request", ("success", ""), ("success", ""), False),
        ("pull_request", ("success", ""), ("failure", ""), False),
        ("pull_request", ("success", ""), ("cancelled", "true"), False),
        ("workflow_dispatch", ("success", ""), ("failure", "true"), False),
    ],
)
@pytest.mark.feature("mutation-stats-baseline-cancel")
def test_the_isolated_job_cancels_after_a_planning_or_statistics_baseline_verdict(
    event: str, plan: tuple[str, str], stats: tuple[str, str], cancels: bool
) -> None:
    cancel = _jobs()["mutation-baseline-cancel"]
    results = {"mutation-plan": plan, "mutation-stats": stats}
    needs = {
        name: SimpleNamespace(result=results[name][0], outputs=SimpleNamespace(baseline_failed=results[name][1]))
        for name in cancel["needs"]
    }
    assert enabled(cancel["if"], event, needs) is cancels


@pytest.mark.feature("mutation-stats-baseline-cancel")
def test_a_passing_statistics_part_keeps_its_collection_and_reports_no_verdict(tmp_path: Path) -> None:
    steps = _jobs()["mutation-stats"]["steps"]
    collect = next(step for step in steps if step.get("name") == COLLECT)
    python = tmp_path / "python"
    python.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" > "$STATS_ARGS"\n')
    python.chmod(0o755)
    result = _run(
        tmp_path, collect["run"], {"BASES": "base", "PART": "1", "PARTS": "3", "STATS_ARGS": str(tmp_path / "args")}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / ".mutation-stats/collected-1").exists()
    assert (tmp_path / "args").read_text().split() == [
        "-m",
        "scripts.ci_mutation",
        "--bases",
        "base",
        "--budget",
        "1080",
        "--stats",
        ".mutation-stats",
        "--stats-part",
        "1",
        "--stats-parts",
        "3",
    ]
    assert _outputs(tmp_path) == ""
    assert all(step["if"] == "failure()" for step in steps if "baseline_failed" in step.get("run", ""))
