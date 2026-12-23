"""A push to dev runs a short set, publishes the dev images and starts the gate; the gate alone runs the full suite and
promotes."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes as lanes
from tests.carried_jobs import is_carried, view

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
ON_DEV = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
SHORT = {"base", "lint", "tick-pattern-tree", "type-gate-tree", "docs", "select", "tests"}
IMAGES = {
    "swarm-image": "swarm-image/publish",
    "worker-image": "swarm-node-image/image",
    "hive-worker-image": "hive-worker/kind",
}
MOVED = {
    "feature-suite",
    "hierarchy-cpu",
    "tick-scale",
    "tick-pattern-tree",
    "sonar-after-unit",
    "launch-hotfix",
    "refresh-durations",
    "mutation-stats-seed",
    "flake-budget",
    "coverage-baseline",
    "promotion-ready",
    "promote",
}


def _workflow(name: str) -> dict[Any, Any]:
    path = WORKFLOWS / name
    assert path.is_file(), f"{name} does not exist"
    return yaml.safe_load(path.read_text())


def _events(workflow: dict[Any, Any]) -> dict[str, Any]:
    return workflow["on"] if "on" in workflow else workflow[True]


def _needs(job: dict[str, Any]) -> set[str]:
    found = job.get("needs", [])
    return {found} if isinstance(found, str) else set(found)


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_a_push_to_dev_starts_the_short_set_and_not_the_full_suite() -> None:
    assert "push" not in _events(_workflow("test.yml"))
    dev = _workflow("dev-push.yml")
    assert _events(dev) == {"push": {"branches": ["dev"]}}
    jobs = dev["jobs"]
    assert _needs(jobs["short-set"]) == SHORT
    assert jobs["short-set"]["if"] == "always()"
    assert set(jobs) == {*SHORT, "short-set", "gate", "hive-worker-contracts", *IMAGES}


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_no_push_waits_for_or_cancels_the_run_of_another() -> None:
    assert _workflow("dev-push.yml")["concurrency"] == {
        "group": "dev-push-${{ github.run_id }}",
        "queue": "single",
        "cancel-in-progress": False,
    }


@pytest.mark.feature("dev-push-tests-a-change-that-reaches-every-test")
@pytest.mark.parametrize(
    ("scope", "tests", "green"),
    [
        ("selected", "success", True),
        ("none", "skipped", True),
        ("full", "skipped", False),
        ("", "skipped", False),
        ("selected", "skipped", False),
        ("selected", "failure", False),
    ],
)
def test_only_a_documentation_change_passes_the_short_set_without_a_test(scope: str, tests: str, green: bool) -> None:
    [step] = [
        step
        for step in _workflow("dev-push.yml")["jobs"]["short-set"]["steps"]
        if step.get("name") == "Require every short check"
    ]
    needs: dict[str, Any] = {name: {"result": "success", "outputs": {}} for name in SHORT}
    needs["select"]["outputs"] = {"scope": scope}
    needs["tests"]["result"] = tests
    ran = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "NEEDS": json.dumps(needs)},
        capture_output=True,
        text=True,
    )
    assert (ran.returncode == 0) is green, ran.stderr


@pytest.mark.feature("dev-push-tests-a-change-that-reaches-every-test")
def test_the_short_run_asks_the_selector_for_its_short_form() -> None:
    steps = yaml.safe_load((ROOT / ".github/jobs/dev-push/select/action.yml").read_text())["runs"]["steps"]
    [select] = [step for step in steps if step.get("id") == "select"]
    [line] = [line for line in select["run"].splitlines() if "scripts.ci_select" in line]
    assert "--short" in line.split()


@pytest.mark.feature("dev-images-follow-the-short-set")
def test_only_a_green_short_set_publishes_the_dev_images() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    for name, recipe in IMAGES.items():
        assert "short-set" in _needs(jobs[name]), name
        green = " && ".join(f"needs.{need}.result == 'success'" for need in sorted(_needs(jobs[name]), reverse=True))
        assert jobs[name]["if"] == f"${{{{ !cancelled() && {green} && needs.short-set.outputs.publish == 'true' }}}}"
        assert jobs[name]["concurrency"] == {
            "group": f"dev-image-{name.removesuffix('-image')}",
            "queue": "single",
            "cancel-in-progress": False,
        }
        assert f'"job": "{recipe}"' in jobs[name]["with"]["command"], name
    [publish] = [step for step in jobs["short-set"]["steps"] if step.get("id") == "publish"]
    assert publish["run"] == 'python3 -m scripts.ci_gate_dispatch publish --head "$GITHUB_SHA"'
    assert jobs["short-set"]["steps"][0]["name"] == "Require every short check"
    for name in ("swarm-image.yml", "swarm-node-image.yml", "hive-worker.yml"):
        assert "push" not in _events(_workflow(name)), name


@pytest.mark.feature("dev-images-follow-the-short-set")
def test_a_push_that_selects_no_test_still_publishes_and_starts_the_gate() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    after = {"tests"}
    while found := {name for name, job in jobs.items() if name not in after and _needs(job) & after}:
        after |= found
    assert after - {"tests"} == {"short-set", "gate", "hive-worker-contracts", *IMAGES}
    for name in after - {"tests"}:
        assert jobs[name]["if"].startswith(("always()", "${{ !cancelled() && ")), name


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_short_run_starts_the_gate_with_the_app_token() -> None:
    gate = _workflow("dev-push.yml")["jobs"]["gate"]
    assert _needs(gate) == {"short-set"}
    assert gate["if"] == "${{ !cancelled() && needs.short-set.result == 'success' }}"
    [mint] = [step for step in gate["steps"] if "create-github-app-token" in step.get("uses", "")]
    assert mint["with"]["permission-actions"] == "write"
    start = gate["steps"][-1]
    assert start["run"] == 'python -m scripts.ci_gate_dispatch start --head "$GITHUB_SHA"'
    assert start["env"] == {"GH_TOKEN": f"${{{{ steps.{mint['id']}.outputs.token }}}}"}


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_one_gate_runs_at_a_time_and_only_the_newest_waits() -> None:
    concurrency = _workflow("test.yml")["concurrency"]
    assert "github.ref == 'refs/heads/dev' && 'promotion-dev' || " in concurrency["group"]
    assert concurrency["queue"] == (
        "${{ github.event_name == 'workflow_dispatch' && github.ref != 'refs/heads/dev' && 'max' || 'single' }}"
    )
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_every_job_the_dev_push_had_runs_on_the_gate() -> None:
    jobs = _workflow("test.yml")["jobs"]
    assert MOVED <= set(jobs)
    for name in MOVED:
        assert ON_DEV in jobs[name]["if"], name
    for name in ("lint", "lint-actions", "semgrep", "test-count", "collect", "type-gate", "docs"):
        assert "github.event_name != 'workflow_dispatch' || needs.admission.result == 'success'" in jobs[name]["if"]
    assert ON_DEV in _workflow("promote.yml")["jobs"]["promote"]["if"]


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_the_gate_refuses_a_base_that_compares_nothing() -> None:
    [admit] = _workflow("test.yml")["jobs"]["admission"]["steps"]
    assert admit["env"]["GATE_BASE"] == "${{ inputs.base }}"
    assert '"$GATE_BASE" == "$GITHUB_SHA"' in admit["run"]
    assert "^[0-9a-f]{40}$" in admit["run"]
    assert _workflow("test.yml")["jobs"]["hierarchy-cpu"]["with"] == {"base": "${{ inputs.base }}"}


@pytest.mark.feature("gate-reuses-the-short-runs-type-gate")
def test_the_gate_and_the_short_run_key_the_tree_type_gate_alike() -> None:
    short = view(_workflow("dev-push.yml")["jobs"]["type-gate-tree"])
    gate = _workflow("test.yml")["jobs"]["type-gate-tree"]
    steps = [{key: value for key, value in step.items() if key != "shell"} for step in short["steps"]]
    assert steps == gate["steps"]
    assert any(step.get("uses") == "./.github/actions/input-key" for step in steps)


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_the_short_set_runs_on_the_home_lab_only_behind_the_protected_executor() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    for name in SHORT - {"base"}:
        assert is_carried(jobs[name]), name
    assert {name for name, job in jobs.items() if "runs-on" in job} == {"base", "short-set", "gate"}
    assert {jobs[name]["runs-on"] for name in ("base", "short-set", "gate")} == {"ubuntu-latest"}
    assert lanes.problems(_workflow("dev-push.yml")) == []


@pytest.mark.feature("dev-push-runs-the-short-set")
@pytest.mark.parametrize("job", ["docs", "lint", "select"])
@pytest.mark.parametrize(("age", "reached"), [(1, 3), (4, 6)])
def test_the_short_jobs_fetch_recent_history_and_all_of_dev_only_for_an_older_base(
    tmp_path: Path, job: str, age: int, reached: int
) -> None:
    steps = yaml.safe_load((ROOT / f".github/jobs/dev-push/{job}/action.yml").read_text())["runs"]["steps"]
    assert steps[0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 300, "persist-credentials": False}
    assert steps[1]["env"] == {"BASE": "${{ fromJSON(inputs.context).base }}"}

    def git(folder: Path, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(folder), *args], text=True).strip()

    remote, clone = tmp_path / "remote", tmp_path / "clone"
    git(tmp_path, "init", "-q", "-b", "dev", str(remote))
    git(remote, "config", "user.email", "test@example.com")
    git(remote, "config", "user.name", "test")
    for number in range(6):
        git(remote, "commit", "-q", "--allow-empty", "-m", str(number))
    git(remote, "branch", "other")
    head, base = git(remote, "rev-parse", "HEAD"), git(remote, "rev-parse", f"HEAD~{age}")
    git(tmp_path, "init", "-q", str(clone))
    git(clone, "remote", "add", "origin", remote.as_uri())
    git(clone, "fetch", "-q", "--no-tags", "--depth=3", "origin", f"+{head}:refs/remotes/origin/dev")
    git(clone, "checkout", "-q", head)
    environment = {**os.environ, "BASE": base, "GITHUB_SHA": head}
    subprocess.run(["bash", "-e", "-c", steps[1]["run"]], cwd=clone, env=environment, check=True)
    assert git(clone, "merge-base", base, "HEAD") == base
    assert git(clone, "rev-list", "--count", "HEAD") == str(reached)
    assert git(clone, "for-each-ref", "--format=%(refname)") == "refs/remotes/origin/dev"
