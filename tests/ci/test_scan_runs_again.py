"""A rule scan of the full gate that only ran out of time runs once more alone; a finding is red at once."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_wiring
from scripts.ci_branch_lanes import lane_problem
from scripts.ci_lab import static_gates

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github/scripts"
STUB = """#!/usr/bin/env bash
mode=outage
[[ "${0##*/}" == python ]] && mode=thread
[[ " $* " == *" --baseline-commit "* ]] && mode=baseline
[[ " $* " == *" --config .semgrep . "* ]] && mode=own
echo "$mode" >> "$RUNNER_TEMP/calls"
[[ " $SLOW " == *" $mode "* ]] && exec sleep 60
[[ " $FOUND " == *" $mode "* ]] && exit 1
for arg in "$@"; do
  [[ "$arg" == --json-output=* ]] && echo '{"results": [], "errors": []}' > "${arg#--json-output=}"
done
exit 0
"""


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/semgrep.yml").read_text())["jobs"]


def _run(
    tmp_path: Path, script: str, slow: str = "", found: str = "", again: str = "true", modes: str = "own baseline"
) -> tuple[int, str, str]:
    repo = tmp_path / "repo"
    (repo / ".semgrep").mkdir(parents=True)
    (repo / ".semgrep/rule.yml").write_text("rules: []\n")
    git = ["git", "-c", "user.name=ci", "-c", "user.email=ci@example.com"]
    for args in (["init", "-q"], ["add", "--all"], ["commit", "-q", "-m", "head"]):
        subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True)
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name in ("python", "semgrep"):
        (binaries / name).write_text(STUB)
        (binaries / name).chmod(0o755)
    outputs = tmp_path / "outputs"
    outputs.touch()
    env = {
        **os.environ,
        "PATH": f"{binaries}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(outputs),
        "BASE": "HEAD",
        "RULES": ".semgrep",
        "CONFIGS": "p/ci",
        "EXCLUDE_RULES": "one.rule",
        "TIMEOUT": "30",
        "WORKER_SECONDS": "5",
        "WORKER_GRACE": "5",
        "MODES": modes,
        "SLOW": slow,
        "FOUND": found,
        "RUN_AGAIN": again,
    }
    done = subprocess.run(
        ["bash", str(SCRIPTS / script), "parallel"], cwd=repo, env=env, capture_output=True, text=True, timeout=50
    )
    return done.returncode, outputs.read_text(), done.stdout + done.stderr


@pytest.mark.feature("scan-out-of-time-runs-again")
@pytest.mark.parametrize(
    ("script", "slow", "output"),
    [
        ("semgrep-guarded.sh", "outage", "late=true\n"),
        ("semgrep-guarded.sh", "thread outage", "late=true\n"),
        ("semgrep-parallel.sh", "own", "own=true\n"),
        ("semgrep-parallel.sh", "baseline", "baseline=true\n"),
    ],
)
def test_a_scan_that_only_ran_out_of_time_asks_for_one_more_run(
    tmp_path: Path, script: str, slow: str, output: str
) -> None:
    code, outputs, text = _run(tmp_path, script, slow=slow)
    assert (code, outputs) == (0, output), text
    assert "ran out of time without a finding; it runs once more" in text


@pytest.mark.feature("scan-out-of-time-runs-again")
@pytest.mark.parametrize(
    ("script", "slow"),
    [("semgrep-guarded.sh", "outage"), ("semgrep-parallel.sh", "own"), ("semgrep-parallel.sh", "baseline")],
)
def test_the_second_run_is_red_when_it_runs_out_of_time_too(tmp_path: Path, script: str, slow: str) -> None:
    code, outputs, text = _run(tmp_path, script, slow=slow, again="")
    assert code != 0, text
    assert outputs == ""


@pytest.mark.feature("scan-out-of-time-runs-again")
@pytest.mark.parametrize(
    ("script", "slow", "found"),
    [
        ("semgrep-guarded.sh", "", "outage"),
        ("semgrep-guarded.sh", "thread", "outage"),
        ("semgrep-guarded.sh", "outage", "thread"),
        ("semgrep-parallel.sh", "", "own"),
        ("semgrep-parallel.sh", "", "baseline"),
        ("semgrep-parallel.sh", "baseline", "own"),
    ],
)
def test_a_finding_is_red_at_once_and_asks_for_no_second_run(
    tmp_path: Path, script: str, slow: str, found: str
) -> None:
    code, outputs, text = _run(tmp_path, script, slow=slow, found=found)
    assert code != 0, text
    assert outputs == ""
    assert (tmp_path / "calls").read_text().split().count(found) == 1


@pytest.mark.feature("scan-out-of-time-runs-again")
def test_only_the_first_run_of_a_scan_may_ask_for_another() -> None:
    jobs = _jobs()
    assert {name for name, job in jobs.items() if "RUN_AGAIN" in job.get("env", {})} == {"scan", "gates"}
    for first, second in (("scan", "scan-again"), ("gates", "gates-again")):
        assert jobs[second]["needs"] == [first]
        assert jobs[second]["steps"] == jobs[first]["steps"]
        assert jobs[second]["runs-on"] == jobs[first]["runs-on"]
        assert jobs[second]["timeout-minutes"] == jobs[first]["timeout-minutes"]
        assert jobs[first]["env"] == {**jobs[second]["env"], "RUN_AGAIN": "true"}
        assert "continue-on-error" not in jobs[second]
        assert lane_problem(jobs[second]["concurrency"], "Semgrep") is None


@pytest.mark.feature("scan-out-of-time-runs-again")
def test_the_second_run_starts_exactly_when_the_first_one_ran_out_of_time() -> None:
    jobs = _jobs()
    step = next(step for step in jobs["gates"]["steps"] if "semgrep-guarded.sh" in step.get("run", ""))
    assert jobs["gates"]["outputs"] == {"late": f"${{{{ steps.{step['id']}.outputs.late }}}}"}
    assert jobs["gates-again"]["if"] == "${{ needs.gates.outputs.late == 'true' }}"
    scan = jobs["scan"]["steps"][-1]
    assert jobs["scan"]["outputs"] == {
        mode: f"${{{{ steps.{scan['id']}.outputs.{mode} }}}}" for mode in ("own", "baseline")
    }
    assert (
        jobs["scan-again"]["if"] == "${{ needs.scan.outputs.own == 'true' || needs.scan.outputs.baseline == 'true' }}"
    )
    assert jobs["scan-again"]["strategy"] == {
        "fail-fast": False,
        "matrix": {
            "scan": "${{ fromJSON(needs.scan.outputs.own != 'true' && '[\"baseline\"]' || "
            "needs.scan.outputs.baseline != 'true' && '[\"own\"]' || '[\"own\", \"baseline\"]') }}"
        },
    }


@pytest.mark.feature("scan-out-of-time-runs-again")
def test_the_guarded_scans_end_early_enough_for_the_other_steps_of_their_job() -> None:
    """Of 116 gates jobs from 26 December 2026 to 2 January 2027 the slowest passing scan took 315 s and everything
    beside it, setup included, at most 79 s."""
    job = _jobs()["gates"]
    step = next(step for step in job["steps"] if "semgrep-guarded.sh" in step.get("run", ""))
    seconds = int(step["env"]["WORKER_SECONDS"])
    assert seconds > 1.3 * 315
    assert seconds + int(step["env"]["WORKER_GRACE"]) + 79 < job["timeout-minutes"] * 60


@pytest.mark.feature("scan-out-of-time-runs-again")
def test_the_lab_lists_no_gate_of_its_own_for_a_second_run() -> None:
    gates = static_gates.discover((ROOT / static_gates.WORKFLOW).read_text(), reusable=ci_wiring.load(ROOT))
    assert {gate.job for gate in gates if gate.job.startswith("semgrep/")} == {
        "semgrep/scan",
        "semgrep/gates",
        "semgrep/feature-tests",
        "semgrep/charts",
    }
