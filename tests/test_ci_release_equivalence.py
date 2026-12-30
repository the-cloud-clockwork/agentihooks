import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.contracts.ci_tiers.test_workflow import enabled
from tests.helpers.workflow_yaml import load_yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
CALLED = "./.github/workflows/release-equivalence.yml"


def _gate_jobs() -> dict[str, dict[str, Any]]:
    return load_yaml(WORKFLOWS / "test.yml")["jobs"]


def _steps() -> list[dict[str, Any]]:
    return load_yaml(WORKFLOWS / "release-equivalence.yml")["jobs"]["compare"]["steps"]


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_only_the_gate_run_compares_the_released_ledger_with_the_graded_head() -> None:
    job = _gate_jobs()["ledger-equivalence"]
    assert job["uses"] == CALLED
    assert job["needs"] == "admission"
    assert job["with"] == {"base": "${{ inputs.base }}"}
    assert enabled(job["if"], "workflow_dispatch", {})
    for event in ("push", "pull_request", "merge_group"):
        assert not enabled(job["if"], event, {})
    assert set(load_yaml(WORKFLOWS / "release-equivalence.yml")[True]) == {"workflow_call"}
    for push in ("dev-push.yml", "dev-short.yml"):
        assert CALLED not in {called.get("uses") for called in load_yaml(WORKFLOWS / push)["jobs"].values()}


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("consumer", ["promotion-ready", "promote"])
@pytest.mark.parametrize("result", ["success", "failure", "skipped", "cancelled"])
def test_only_a_successful_comparison_lets_the_release_out(consumer: str, result: str) -> None:
    job = _gate_jobs()[consumer]
    needs = {
        name: SimpleNamespace(result="success", outputs=SimpleNamespace(analysis="A1", sonar="run"))
        for name in job["needs"]
    }
    needs["ledger-equivalence"].result = result
    assert enabled(job["if"], "workflow_dispatch", needs) == (result == "success")


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize(
    ("path", "changed"),
    [
        ("scripts/swarm_ledger/static/js/chat.js", "true"),
        ("tests/swarm_ledger/page_replay.json", "true"),
        (".github/workflows/release-equivalence.yml", "true"),
        ("scripts/swarm/tick.py", "false"),
    ],
)
def test_the_comparison_starts_when_a_ledger_file_changed_since_the_release(
    tmp_path: Path, path: str, changed: str
) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    (origin / path).parent.mkdir(parents=True)
    (origin / path).write_text("released")
    _git(origin, "add", ".")
    _git(origin, "commit", "-qm", "released")
    released = _git(origin, "rev-parse", "HEAD")
    (origin / path).write_text("changed")
    _git(origin, "commit", "-qam", "changed")
    _git(tmp_path, "clone", "-q", "--depth=1", origin.as_uri(), "head")
    output = tmp_path / "output"
    [select] = [step for step in _steps() if step.get("id") == "base"]
    subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", select["run"]],
        cwd=tmp_path,
        env={**os.environ, "BASE": released, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    assert output.read_text() == f"sha={released}\nchanged={changed}\n"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_the_released_copy_grades_storage_and_pages_and_each_step_waits_for_a_change() -> None:
    steps = _steps()
    [select] = [index for index, step in enumerate(steps) if step.get("id") == "base"]
    assert all("steps.base.outputs.changed == 'true'" in step["if"] for step in steps[select + 1 :])
    assert not any(step.get("continue-on-error") for step in steps)
    assert [step["run"] for step in steps if "equivalence.sh" in step.get("run", "")] == [
        f'bash "$GRADER/tests/swarm_ledger/equivalence.sh" {part}' for part in ("plant", "store", "page")
    ]
    job = load_yaml(WORKFLOWS / "release-equivalence.yml")["jobs"]["compare"]
    assert job["env"]["GRADER"] == "${{ github.workspace }}/base"
    assert not [step for step in steps if "GITHUB_ENV" in step.get("run", "") or "GRADER" in step.get("env", {})]
    assert {step["with"]["path"]: step["with"]["ref"] for step in steps if "checkout@" in step.get("uses", "")} == {
        "head": "${{ github.event.inputs.head || github.sha }}",
        "base": "${{ steps.base.outputs.sha }}",
    }


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("part", ["plant", "store", "page"])
def test_a_released_copy_that_cannot_run_is_red(tmp_path: Path, part: str) -> None:
    script = tmp_path / "base/tests/swarm_ledger/equivalence.sh"
    script.parent.mkdir(parents=True)
    script.write_text("echo 'No module named redis' >&2; exit 1")
    [step] = [step for step in _steps() if step.get("run", "").endswith(f'equivalence.sh" {part}')]
    assert "continue-on-error" not in step and "||" not in step["run"]
    env = {**os.environ, "GRADER": str(tmp_path / "base")}
    done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.returncode == 1
    assert done.stderr == "No module named redis\n"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_the_released_side_runs_in_an_environment_from_its_own_lock() -> None:
    job = load_yaml(WORKFLOWS / "release-equivalence.yml")["jobs"]["compare"]
    assert job["env"]["BASE_PYTHON"] == "${{ github.workspace }}/base-python/bin/python"
    head, base = [step["run"] for step in job["steps"] if "pip install" in step.get("run", "")]
    assert "--system" in head and "./head[" in head and "base" not in head
    assert "uv venv" in base and "./head" not in base and "--system" not in base
    installed = next(line for line in base.splitlines() if "./base[" in line)
    for word in ('--python "$BASE_PYTHON"', "base/.github/test-requirements.lock", "base/.github/test-excludes.txt"):
        assert word in installed


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("released_has_it", [False, True], ids=["older-release", "release-through-the-package"])
def test_only_the_head_environment_leads_the_bare_ledger_names_to_the_package(
    tmp_path: Path, released_has_it: bool
) -> None:
    runs = [step.get("run", "") for step in _steps()]
    [names] = [index for index, run in enumerate(runs) if "package_names" in run]
    [installed] = [index for index, run in enumerate(runs) if "pip install --system" in run]
    [planted] = [index for index, run in enumerate(runs) if run.endswith('equivalence.sh" plant')]
    assert installed < names < planted
    assert "BASE_PYTHON" not in runs[names] and "base/" not in runs[names]
    for side in ("head-python", "base-python"):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / side)], check=True)
    (tmp_path / "head").symlink_to(ROOT)
    released = tmp_path / "base/tests/swarm_ledger/package_names.py"
    if released_has_it:
        released.parent.mkdir(parents=True)
        released.touch()
    env = {**os.environ, "PATH": f"{tmp_path / 'head-python/bin'}:{os.environ['PATH']}"}
    env["GRADER"] = str(tmp_path / "base")
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", runs[names]], cwd=tmp_path, env=env, check=True)
    look = "import sys; print('PackageNames' in [type(f).__name__ for f in sys.meta_path])"
    found = {
        side: subprocess.run(
            [str(tmp_path / side / "bin/python"), "-I", "-c", look], check=True, capture_output=True, text=True
        ).stdout.strip()
        for side in ("head-python", "base-python")
    }
    assert found == {"head-python": str(not released_has_it), "base-python": "False"}


STUB = """#!/usr/bin/env bash
echo "SIDE $*" >> "$CALLS"
case "$*" in
  *expected_changes.py*fault.json) exit 3 ;;
  *fault-chat*) echo fault > "${!#}" ;;
  *_replay.py*) echo same > "${!#}" ;;
esac
"""


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize("own", [True, False], ids=["own-environment", "one-environment"])
def test_only_the_released_side_replays_in_the_released_environment(tmp_path: Path, own: bool) -> None:
    for side in ("head", "base"):
        python = tmp_path / side / "python"
        python.parent.mkdir()
        python.write_text(STUB.replace("SIDE", side))
        python.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path / 'head'}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    env |= {"CALLS": str(tmp_path / "calls")} | ({"BASE_PYTHON": str(tmp_path / "base/python")} if own else {})
    for part in ("store", "page"):
        script = str(ROOT / "tests/swarm_ledger/equivalence.sh")
        subprocess.run(["bash", script, part], cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
    replays = [line for line in (tmp_path / "calls").read_text().splitlines() if "_replay.py" in line]
    ran = {
        (line.split()[0], next(Path(word).name for word in line.split()[2:] if word.startswith(str(tmp_path))))
        for line in replays
    }
    released = "base" if own else "head"
    assert ran == {(released, "base"), ("head", "head"), ("head", "fault-store"), ("head", "fault-chat")}
