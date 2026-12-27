import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent


def _self_plant_changed(tmp_path: Path, edited: str) -> str:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    [step] = [step for step in steps if step.get("id") == "self-plant"]
    repo = tmp_path / "repo"
    (repo / "scripts/ci_mutation").mkdir(parents=True)
    (repo / "scripts/ci_mutation/__init__.py").write_text("x = 1\n")
    (repo / "docs").mkdir()
    (repo / "docs/guide.md").write_text("old\n")
    (repo / ".github").mkdir()
    for name in ("test-requirements.lock", "test-excludes.txt", "test-constraints.txt"):
        (repo / ".github" / name).write_text("old\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", "--detach", str(tmp_path / "base"), "HEAD"], check=True)
    (repo / edited).write_text("new\n")
    subprocess.run([*git, "commit", "-qam", "head"], check=True)
    (repo / "scripts/ci_mutation/__pycache__").mkdir()
    (repo / "scripts/ci_mutation/__pycache__/__init__.cpython-312.pyc").write_bytes(b"\0")
    output = tmp_path / "output"
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(output)}
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=repo, env=env, check=True, capture_output=True, text=True)
    return output.read_text()


def test_a_docs_only_diff_reports_no_mutation_gate_change(tmp_path: Path) -> None:
    assert _self_plant_changed(tmp_path, "docs/guide.md") == "changed=false\n"


def test_a_mutation_gate_source_change_still_plants(tmp_path: Path) -> None:
    assert _self_plant_changed(tmp_path, "scripts/ci_mutation/__init__.py") == "changed=true\n"


@pytest.mark.feature("tracked-test-lock-cache-keys")
def test_a_test_requirements_lock_change_still_plants(tmp_path: Path) -> None:
    assert _self_plant_changed(tmp_path, ".github/test-requirements.lock") == "changed=true\n"


@pytest.mark.feature("test-install-inputs-cache-keys")
@pytest.mark.parametrize("path", [".github/test-excludes.txt", ".github/test-constraints.txt"])
def test_a_test_excludes_or_constraints_change_plants(tmp_path: Path, path: str) -> None:
    assert _self_plant_changed(tmp_path, path) == "changed=true\n"


def _grade(tmp_path: Path, code: int) -> subprocess.CompletedProcess[str]:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    [step] = [step for step in steps if "self-plant-$mode" in step.get("run", "")]
    grader = tmp_path / "grader/tests/mutation_self_plant/plant.py"
    grader.parent.mkdir(parents=True)
    grader.write_text(f"print('planted fault')\nraise SystemExit({code})\n")
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "python").symlink_to(sys.executable)
    env = {
        **os.environ,
        **step["env"],
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_WORKSPACE": str(_ROOT),
        "PATH": f"{commands}:{os.environ['PATH']}",
    }
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True)


@pytest.mark.feature("mutation-self-plant-on-the-gate")
def test_self_plant_has_no_report_only_deadline() -> None:
    steps = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]
    [step] = [step for step in steps if "self-plant-$mode" in step.get("run", "")]
    assert "REPORT_ONLY_UNTIL" not in step["env"]
    assert "REPORT_ONLY_UNTIL" not in step["run"]


@pytest.mark.feature("mutation-self-plant-on-the-gate")
def test_a_failed_plant_fails_the_job(tmp_path: Path) -> None:
    result = _grade(tmp_path, 1)
    assert result.returncode == 1, result.stdout
    assert "planted fault" in result.stdout
    assert "::error::The mutation gate self plant failed in kill mode." in result.stdout
    assert "::error::The mutation gate self plant failed in survive mode." in result.stdout
    assert "::warning::" not in result.stdout


@pytest.mark.feature("mutation-self-plant-on-the-gate")
def test_a_clean_plant_passes_without_a_warning(tmp_path: Path) -> None:
    result = _grade(tmp_path, 0)
    assert result.returncode == 0, result.stdout
    assert "The kill self plant passed." in result.stdout
    assert "The survive self plant passed." in result.stdout
    assert "::warning::" not in result.stdout


@pytest.mark.feature("mutation-self-plant-on-the-gate")
def test_a_self_plant_step_error_fails_the_job(tmp_path: Path) -> None:
    (tmp_path / "self-plant-kill.pid").mkdir()
    result = _grade(tmp_path, 0)
    assert result.returncode != 0
    assert "self-plant-kill.pid" in result.stderr
