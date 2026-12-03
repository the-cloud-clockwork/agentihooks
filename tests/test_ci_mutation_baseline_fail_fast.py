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


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def _job() -> dict[str, Any]:
    return _jobs()["mutation-plan"]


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
  trap 'touch "$EARLIER_STOPPED"; exit 143' TERM
  touch "$EARLIER_PENDING"
  while [[ ! -e "$CANCEL_RECORD" ]]; do sleep 0.01; done
  touch "$EARLIER_COMPLETED"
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
    gh.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf \'%s\\n\' "$@" > "$CANCEL_RECORD"\n')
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
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "CANCEL_RECORD": str(tmp_path / "cancel-args"),
        "EARLIER_PENDING": str(tmp_path / "earlier-pending"),
        "EARLIER_STOPPED": str(tmp_path / "earlier-stopped"),
        "EARLIER_COMPLETED": str(tmp_path / "earlier-completed"),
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
def test_a_failed_baseline_finishes_planning_and_stops_other_parts_without_cancelling(tmp_path: Path) -> None:
    result = _run_stats(tmp_path, "baseline", "pull_request", parts=2)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "outputs").read_text().splitlines() == ["baseline_failed=true"]
    assert not (tmp_path / "cancel-args").exists()
    assert (tmp_path / "earlier-stopped").exists()
    assert not (tmp_path / "earlier-completed").exists()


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
    outputs = tmp_path / "outputs"
    assert (outputs.read_text() if outputs.exists() else "") == ("baseline_failed=true\n" if mode == "baseline" else "")


@pytest.mark.feature("mutation-baseline-fail-fast")
def test_cancellation_has_a_separate_job_without_head_code_and_waits_for_evidence() -> None:
    jobs = _jobs()
    plan, cancel = jobs["mutation-plan"], jobs["mutation-baseline-cancel"]
    assert "actions" not in plan.get("permissions", {})
    assert cancel["permissions"] == {"contents": "read", "actions": "write"}
    assert cancel["needs"] == ["mutation-plan", "mutation-stats"]
    assert cancel["if"] == (
        "${{ always() && github.event_name == 'pull_request' && ((needs.mutation-plan.result == 'failure' "
        "&& needs.mutation-plan.outputs.baseline_failed == 'true') || (needs.mutation-stats.result == 'failure' "
        "&& needs.mutation-stats.outputs.baseline_failed == 'true')) }}"
    )
    assert len(cancel["steps"]) == 1
    assert set(cancel["steps"][0]) == {"name", "env", "run"}
    assert plan["outputs"]["baseline_failed"] == "${{ steps.stats.outputs.baseline_failed || 'false' }}"
    stats = next(step for step in plan["steps"] if step.get("id") == "stats")
    assert "GH_TOKEN" not in stats["env"]
    names = [step.get("name") for step in plan["steps"]]
    assert names.index(stats["name"]) < names.index("Prepare stats evidence") < names.index("Upload stats evidence")
    evidence = next(step for step in plan["steps"] if step.get("name") == "Upload stats evidence")
    assert evidence["if"] == "failure() && steps.stats.outcome == 'failure'"
    assert "mutation-baseline-cancel" not in jobs["gate-required"]["needs"]


@pytest.mark.feature("mutation-baseline-fail-fast")
def test_only_the_isolated_job_annotates_then_cancels_the_same_run(tmp_path: Path) -> None:
    step = _jobs()["mutation-baseline-cancel"]["steps"][0]
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' \"$@\" > \"$CANCEL_RECORD\"\nprintf 'cancel called\\n'\n"
    )
    gh.chmod(0o755)
    record = tmp_path / "cancel-args"
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "CANCEL_RECORD": str(record),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "41",
            "CHEAP_CHECK": step["env"]["CHEAP_CHECK"],
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        "::error::Mutation clean baseline failed; cancelling remaining pull request jobs.",
        "cancel called",
    ]
    assert record.read_text().splitlines() == ["api", "--method", "POST", "repos/o/r/actions/runs/41/cancel"]
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}", "CHEAP_CHECK": "Mutation clean baseline"}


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
