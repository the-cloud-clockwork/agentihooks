import json
from pathlib import Path

import pytest
import yaml

from scripts.ci_branch_lanes import problems

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


def test_writer_lock_keys_inputs_before_starting_the_postgres_scenario() -> None:
    caller = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["writer-lock"]
    assert caller["uses"] == "./.github/workflows/writer-lock.yml"
    workflow = yaml.safe_load((ROOT / ".github/workflows/writer-lock.yml").read_text())
    assert problems(workflow) == []
    jobs = workflow["jobs"]
    key = jobs["inputs"]
    assert "services" not in key
    expected = {
        "hit": "${{ steps.key.outputs.hit }}",
        "key": "${{ steps.key.outputs.key }}",
    }
    if "hive-join" in jobs:
        expected["hive_join"] = "${{ steps.hive-join.outputs.due }}"
    if "tick" in jobs:
        expected["tick"] = "${{ steps.tick.outputs.due }}"
    if "events" in jobs:
        expected["events"] = "${{ steps.events.outputs.due }}"
    if "features" in jobs:
        expected["features"] = "${{ steps.features.outputs.due }}"
    if "lab-sandbox" in jobs:
        expected["lab_sandbox"] = "${{ steps.lab-sandbox.outputs.due }}"
    assert key["outputs"] == expected
    [lookup] = [step for step in key["steps"] if step.get("uses") == "./.github/actions/input-key"]
    assert lookup["id"] == "key"
    assert lookup["with"]["job"] == "writer-lock"
    scenario = jobs["scenario"]
    assert scenario["needs"] == ["inputs"]
    assert scenario["if"] == "github.event_name == 'workflow_dispatch' || needs.inputs.outputs.hit != 'true'"
    assert "postgres" not in scenario["services"]
    image = "pgvector/pgvector:0.8.0-pg16"
    assert scenario["services"]["pgvector"]["image"] == image
    steps = scenario["steps"]
    start = steps[0]
    assert start["name"] == "Start the ledger Postgres from the service image"
    assert "if" not in start
    assert start["run"] == (
        "docker run --pull never --rm -d --name writer-lock-postgres -p 127.0.0.1:5432:5432"
        f" -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=ledger {image}\n"
    )
    ready = next(i for i, step in enumerate(steps) if step.get("name") == "Wait for the ledger Postgres")
    assert any(step.get("name") == "Install dependencies" for step in steps[:ready])
    assert ready == len(steps) - 3
    assert "until docker exec writer-lock-postgres pg_isready -h 127.0.0.1 -p 5432 -d ledger" in steps[ready]["run"]
    assert not any("pull-runtime-image" in step.get("run", "") for step in steps)
    assert scenario["timeout-minutes"] >= 15
    assert scenario["services"]["pgvector"]["image"] == "pgvector/pgvector:0.8.0-pg16"
    assert scenario["services"]["pgvector"]["ports"] == ["5433:5432"]
    assert scenario["env"]["MEMORY_TEST_POSTGRES_URL"] == "postgresql://postgres@127.0.0.1:5433/memory"
    assert "tests/swarm_ledger/test_postgres_writer_lock.py" in steps[-2]["run"]
    assert "tests/swarm_ledger/test_postgres_outbox.py" in steps[-2]["run"]
    assert "tests/swarm_ledger/test_postgres_writer_floor.py" in steps[-2]["run"]
    assert "tests/swarm_ledger/test_postgres_repository.py" in steps[-2]["run"]
    assert "tests/test_memory_postgres_parity.py" in steps[-2]["run"]
    assert "grep -q ' 38 passed'" in steps[-2]["run"]
    assert steps[-1]["uses"] == "./.github/actions/input-key/save"
    assert steps[-1]["if"] == "github.event_name == 'push' || github.event_name == 'workflow_dispatch'"
    assert steps[-1]["with"] == {"key": "${{ needs.inputs.outputs.key }}"}


@pytest.mark.feature("writer-lock-announced-without-old-pull-request-jobs")
def test_the_registry_accepts_the_writer_lock_and_its_lab_version_without_the_old_pull_request_jobs() -> None:
    blobs = json.loads((ROOT / "tests/registry/FROZEN_GATES.json").read_text())[".github/workflows/writer-lock.yml"]
    plain, lab = (yaml.safe_load((ROOT / "tests/registry/FROZEN_CANDIDATES" / blob).read_text()) for blob in blobs[-2:])
    assert set(plain["jobs"]) == {"inputs", "lab-sandbox", "scenario"}
    assert set(lab["jobs"]) == {"lab-admission", *plain["jobs"]}
    for workflow in (plain, lab):
        jobs = workflow["jobs"]
        assert set(jobs["inputs"]["outputs"]) == {"hit", "key"}
        assert [step["name"] for step in jobs["inputs"]["steps"] if "name" in step] == ["Key the declared inputs"]
        assert jobs["lab-sandbox"]["if"] == "github.workflow == 'Writer lock'"


@pytest.mark.feature("writer-lock-announced-without-old-pull-request-jobs")
def test_the_registry_accepts_the_result_reuse_without_a_check_for_old_pull_request_runs() -> None:
    blob = json.loads((ROOT / "tests/registry/FROZEN_GATES.json").read_text())["scripts/ci_reuse.py"][-1]
    assert "reused-branch-" not in (ROOT / "tests/registry/FROZEN_CANDIDATES" / blob).read_text()


def test_writer_lock_key_covers_the_scenario_repository_and_install_inputs():
    entry = json.loads((ROOT / ".github/input-keys.json").read_text())["writer-lock"]
    assert {
        "scripts",
        "profiles",
        "hooks",
        "tests/conftest.py",
        "tests/swarm_ledger",
        "tests/test_memory_postgres_parity.py",
        "tests/sv2_idx02_cases.py",
        "tests/sv2_idx04_cases.py",
        "tests/sv2_idx05_cases.py",
        "tests/fixtures/swarm_v2",
        "pyproject.toml",
        ".github/test-excludes.txt",
        ".github/workflows/writer-lock.yml",
    } <= set(entry["paths"])
    assert "postgres 16" in entry["tools"]
    assert "pgvector 0.8.0 pg16" in entry["tools"]


def test_writer_lock_install_uses_trusted_version_without_scanning_git():
    workflow = yaml.safe_load((ROOT / ".github/workflows/writer-lock.yml").read_text())
    steps = workflow["jobs"]["scenario"]["steps"]
    [install] = [step for step in steps if step.get("name") == "Install dependencies"]
    assert install.get("env", {}).get("SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS") == (
        "0.dev${{ github.run_number }}"
    )


def test_writer_lock_version_inference_bypasses_a_stalled_git_status(monkeypatch):
    import subprocess

    from setuptools_scm import get_version

    workflow = yaml.safe_load((ROOT / ".github/workflows/writer-lock.yml").read_text())
    steps = workflow["jobs"]["scenario"]["steps"]
    [install] = [step for step in steps if step.get("name") == "Install dependencies"]
    monkeypatch.delenv("SETUPTOOLS_SCM_PRETEND_VERSION", raising=False)
    monkeypatch.delenv("SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS", raising=False)

    def stalled_status(root, config):
        raise subprocess.TimeoutExpired(["git", "status", "--porcelain", "--untracked-files=no"], 40)

    with pytest.raises(subprocess.TimeoutExpired, match="40 seconds"):
        get_version(root=str(ROOT), dist_name="agentihooks", parse=stalled_status)
    for key, value in install.get("env", {}).items():
        monkeypatch.setenv(key, value.replace("${{ github.run_number }}", "123"))
    assert get_version(root=str(ROOT), dist_name="agentihooks", parse=stalled_status) == "0.dev123"
