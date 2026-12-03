import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.unit


def _job() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["mutation-plan"]


def _run_stats(tmp_path: Path, mode: str, event: str, parts: int = 1) -> subprocess.CompletedProcess[str]:
    step = next(step for step in _job()["steps"] if step.get("id") == "stats")
    python = tmp_path / "python"
    python.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
part=0
output=
while (( $# )); do
  case "$1" in
    --stats-part) part="$2"; shift ;;
    --output) output="$2"; shift ;;
  esac
  shift
done
[[ -z "${GH_TOKEN:-}" ]] || { echo 'Cancellation token reached tests'; exit 91; }
if [[ "$STATS_PARTS" == 2 && "$part" == 0 ]]; then
  touch "$EARLIER_PENDING"
  while [[ ! -e "$RELEASE_EARLIER" ]]; do sleep 0.01; done
  rm "$EARLIER_PENDING"
  exit 0
fi
if [[ "$STATS_PARTS" == 2 ]]; then
  while [[ ! -e "$EARLIER_PENDING" ]]; do sleep 0.01; done
fi
mkdir -p "$output"
case "$BASELINE_MODE" in
  pass) printf '{"failing_tests": []}' > "$output/report.json" ;;
  baseline) printf '{"failing_tests": ["tests/test_sample.py::test_baseline"]}' > "$output/report.json"; exit 7 ;;
  generic) printf '{"failing_tests": [], "failed": 1}' > "$output/report.json"; exit 3 ;;
  missing) exit 3 ;;
esac
"""
    )
    python.chmod(0o755)
    gh = tmp_path / "gh"
    gh.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
[[ -n "$GH_TOKEN" ]]
if [[ -e "$EARLIER_PENDING" ]]; then touch "$CANCEL_EARLY"; fi
printf '%s\n' "$@" > "$CANCEL_RECORD"
printf 'cancel called\n'
touch "$RELEASE_EARLIER"
"""
    )
    gh.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "PARTS": json.dumps(list(range(parts))),
        "STATS_PARTS": str(parts),
        "BASES": "base",
        "BASELINE_MODE": mode,
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "41",
        "CANCEL_RECORD": str(tmp_path / "cancel-args"),
        "EARLIER_PENDING": str(tmp_path / "earlier-pending"),
        "CANCEL_EARLY": str(tmp_path / "cancel-early"),
        "RELEASE_EARLIER": str(tmp_path / "release-earlier"),
    }
    if "GH_TOKEN" in step["env"]:
        env["GH_TOKEN"] = "unused-test-token"
    command = ["/bin/bash", "-e", "-o", "pipefail", "-c", step["run"]]
    with subprocess.Popen(
        command,
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise
        return subprocess.CompletedProcess(command, process.wait(), stdout, stderr)


@pytest.mark.feature("mutation-baseline-fail-fast")
def test_a_failed_baseline_cancels_the_same_run_before_an_earlier_part_finishes(tmp_path: Path) -> None:
    result = _run_stats(tmp_path, "baseline", "pull_request", parts=2)
    assert result.returncode == 1, result.stdout + result.stderr
    record = tmp_path / "cancel-args"
    assert record.exists(), result.stdout + result.stderr
    assert record.read_text().splitlines() == ["api", "--method", "POST", "repos/o/r/actions/runs/41/cancel"]
    assert (tmp_path / "cancel-early").exists()
    assert result.stdout.index("::error::Mutation clean baseline failed") < result.stdout.index("cancel called")


@pytest.mark.parametrize(
    ("mode", "event", "status"),
    [
        ("pass", "pull_request", 0),
        ("generic", "pull_request", 1),
        ("missing", "pull_request", 1),
        ("baseline", "workflow_dispatch", 1),
        ("baseline", "push", 1),
    ],
)
@pytest.mark.feature("mutation-baseline-fail-fast")
def test_other_stats_results_keep_their_status_without_cancelling(
    tmp_path: Path, mode: str, event: str, status: int
) -> None:
    result = _run_stats(tmp_path, mode, event)
    assert result.returncode == status, result.stdout + result.stderr
    assert not (tmp_path / "cancel-args").exists()
    assert "Cancellation token reached tests" not in result.stdout


@pytest.mark.feature("mutation-baseline-fail-fast")
def test_only_mutation_planning_gets_the_workflow_cancellation_permission() -> None:
    job = _job()
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    checkout = next(step for step in job["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["persist-credentials"] is False
    stats = next(step for step in job["steps"] if step.get("id") == "stats")
    assert stats["env"]["GH_TOKEN"] == "${{ github.token }}"
    app = next(step for step in job["steps"] if step.get("id") == "app-token")
    assert app["with"]["permission-actions"] == "read"


@pytest.mark.feature("mutation-baseline-fail-fast")
def test_baseline_cancellation_remains_registered() -> None:
    record = ROOT / "feature-map.d/39be3d28de3dc63cbb46d34543a570d4553614e49479e646da65f88a99b25874.json"
    assert json.loads(record.read_text())["id"] == "mutation-baseline-fail-fast"


@pytest.mark.parametrize(
    "extra",
    [
        "",
        "\ngh api repos/o/r/actions/runs/99",
        "\ncurl https://api.github.com/repos/o/r",
        '\nprintf "%s" "${{ github.token }}"',
        '\ngh api --method POST "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/cancel"',
    ],
)
@pytest.mark.feature("mutation-baseline-fail-fast")
def test_baseline_cancellation_does_not_allow_unrelated_api_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str
) -> None:
    from tests import test_ci_pull_request_api as policy

    stats = next(step for step in _job()["steps"] if step.get("id") == "stats")
    stats["run"] += extra
    workflows = tmp_path / ".github/workflows"
    workflows.mkdir(parents=True)
    (workflows / "test.yml").write_text(yaml.safe_dump({"jobs": {"mutation-plan": {"steps": [stats]}}}))
    monkeypatch.setattr(policy, "ROOT", tmp_path)
    if extra:
        with pytest.raises(AssertionError):
            policy.test_no_step_on_any_event_holds_the_workflow_token_or_calls_the_api()
    else:
        policy.test_no_step_on_any_event_holds_the_workflow_token_or_calls_the_api()
