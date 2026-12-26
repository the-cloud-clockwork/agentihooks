import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.contracts.ci_tiers.test_workflow import enabled

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent


def _workflow() -> dict:
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())


@pytest.mark.parametrize("exit_code", [0, 3], ids=["success", "failure"])
@pytest.mark.feature("lab-static-jobs-hold-lab-steps")
def test_the_collection_step_propagates_its_exit_code(tmp_path: Path, exit_code: int) -> None:
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text(f"#!/usr/bin/env bash\nexit {exit_code}\n")
    python.chmod(0o755)
    step = next(
        step for step in _workflow()["jobs"]["collect"]["steps"] if step.get("name") == "Collect the head's tests"
    )
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(
            os.environ,
            PATH=f"{binary}:{os.environ['PATH']}",
            COLLECTED=str(tmp_path / "collected.json"),
        ),
        capture_output=True,
        text=True,
    )
    assert outcome.returncode == exit_code


@pytest.mark.feature("collect-dev-checkout-fetches-graded-history")
def test_the_collection_of_a_dev_gate_fetches_only_the_history_of_the_graded_commit() -> None:
    first, second = _workflow()["jobs"]["collect"]["steps"][:2]
    checkout = first["with"]
    assert second["with"] == checkout
    assert set(checkout) == {"ref", "fetch-depth", "filter"}
    assert checkout["ref"] == "${{ github.event.inputs.head || github.sha }}"
    assert checkout["filter"] == "blob:none"
    depth = str(checkout["fetch-depth"])
    assert depth.endswith("&& 2147483647 || 0 }}")
    assert [event for event in ("merge_group", "workflow_dispatch") if enabled(depth, event, {})] == [
        "workflow_dispatch"
    ]
    assert not enabled(depth, "workflow_dispatch", {}, ref="refs/heads/feature")


def _git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=gate", "-c", "user.email=gate@example.com"]
    done = subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.mark.parametrize("known", [True, False], ids=["held", "missing"])
@pytest.mark.feature("collect-dev-checkout-fetches-graded-history")
def test_the_collection_reads_its_base_from_the_graded_history_alone_and_fails_on_a_missing_base(
    tmp_path: Path, known: bool
) -> None:
    origin, work, runner = tmp_path / "origin", tmp_path / "work", tmp_path / "runner"
    for folder in (origin, work, runner):
        folder.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "promoted")
    promoted = _git(origin, "rev-parse", "HEAD")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "graded")
    graded = _git(origin, "rev-parse", "HEAD")
    _git(work, "init", "-q")
    _git(work, "fetch", "-q", "--no-tags", "--depth=2147483647", origin.as_uri(), graded)
    _git(work, "checkout", "-q", "--detach", graded)
    step = next(s for s in _workflow()["jobs"]["collect"]["steps"] if s.get("name") == "Check out the base revision")
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=work,
        env=dict(os.environ, BASE=promoted if known else "1" * 40, RUNNER_TEMP=str(runner)),
        capture_output=True,
        text=True,
    )
    assert (outcome.returncode == 0) is known
    assert (runner / "base").exists() is known
    if known:
        assert _git(runner / "base", "rev-parse", "HEAD") == promoted
