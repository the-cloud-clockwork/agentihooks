"""The coverage upload of a unit part that runs beside the steps after it."""

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
BESIDE = ROOT / ".github/actions/retry-upload/beside.sh"
START = "Start the coverage upload"
TAKE = "Wait for the coverage upload"
RETRIED = "Upload coverage"
ARTIFACT = "coverage-3.12-7"
PATHS = ".coverage\njs-coverage/\ndep-inputs/\nreused-coverage/\n"
INPUTS = {
    "INPUT_NAME": ARTIFACT,
    "INPUT_PATH": PATHS,
    "INPUT_RETENTION-DAYS": "7",
    "INPUT_INCLUDE-HIDDEN-FILES": "true",
    "INPUT_IF-NO-FILES-FOUND": "error",
    "INPUT_COMPRESSION-LEVEL": "6",
    "INPUT_OVERWRITE": "true",
}
UPLOADER = """#!/usr/bin/env bash
tr '\\0' ' ' < "/proc/$PPID/cmdline" > seen-command
env -0 > seen-env
while [[ ! -e finish ]]; do sleep 0.05; done
cp -r .coverage dep-inputs store/
echo "::set-output name=artifact-id::1"
exit "$(< finish)"
"""


def _runner(tmp_path: Path) -> dict[str, str]:
    """Lay out a runner whose uploader sends a recorded coverage folder to store once a file named finish appears."""
    uploader = tmp_path / "_work/_actions/actions/upload-artifact/v4/dist/upload/index.js"
    uploader.parent.mkdir(parents=True)
    uploader.touch()
    workspace = tmp_path / "workspace"
    (workspace / "dep-inputs").mkdir(parents=True)
    (workspace / "store").mkdir()
    (workspace / ".coverage").write_bytes(bytes(range(256)) * 64)
    (workspace / "dep-inputs/one.jsonl").write_text('{"test": "one"}\n')
    node = tmp_path / "node"
    node.write_text(UPLOADER)
    node.chmod(0o755)
    (tmp_path / "temp").mkdir()
    (tmp_path / "output").touch()
    return {
        "PATH": os.environ["PATH"],
        "RUNNER_TEMP": str(tmp_path / "temp"),
        "RUNNER_WORKSPACE": str(tmp_path / "_work/agentihooks"),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "ARTIFACT": ARTIFACT,
        "PATHS": PATHS,
        "RETENTION_DAYS": "7",
        "NODE": str(node),
    }


def _beside(tmp_path: Path, env: dict[str, str], action: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(BESIDE), action],
        cwd=tmp_path / "workspace",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 20
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


def _steps() -> list[dict[str, Any]]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["unit"]["steps"]


@pytest.mark.feature("unit-coverage-upload-beside")
def test_the_start_returns_while_the_upload_runs_and_the_wait_sees_every_byte_arrive(tmp_path: Path) -> None:
    env, workspace = _runner(tmp_path), tmp_path / "workspace"
    started = _beside(tmp_path, env, "start")
    assert started.returncode == 0, started.stderr
    _wait_for(workspace / "seen-env")
    assert not (workspace / "store/.coverage").exists()

    (workspace / "finish").write_text("0")
    taken = _beside(tmp_path, env, "take")

    assert taken.returncode == 0, taken.stderr
    assert (tmp_path / "output").read_text() == "arrived=true\n"
    for name in (".coverage", "dep-inputs/one.jsonl"):
        assert (workspace / "store" / name).read_bytes() == (workspace / name).read_bytes()
    seen = dict(line.split("=", 1) for line in (workspace / "seen-env").read_text().split("\0") if line)
    assert {name: value for name, value in seen.items() if name.startswith("INPUT_")} == INPUTS
    assert seen["GITHUB_OUTPUT"] == ""
    assert not [line for line in taken.stdout.splitlines() if line.startswith("::")]


@pytest.mark.feature("unit-coverage-upload-beside")
def test_the_watchdog_of_a_neighbour_upload_never_names_the_upload_beside_it(tmp_path: Path) -> None:
    env, workspace = _runner(tmp_path), tmp_path / "workspace"
    assert _beside(tmp_path, env, "start").returncode == 0
    _wait_for(workspace / "seen-env")
    (workspace / "finish").write_text("0")
    assert _beside(tmp_path, env, "take").returncode == 0

    action = yaml.safe_load((BESIDE.parent / "action.yml").read_text())
    watched = {
        step["env"]["UPLOAD_PROCESS"] for step in action["runs"]["steps"] if "UPLOAD_PROCESS" in step.get("env", {})
    }
    command = (workspace / "seen-command").read_text()
    assert "require(" in command
    assert watched and not [pattern for pattern in watched if re.search(pattern, command)]


@pytest.mark.feature("unit-coverage-upload-beside")
def test_the_upload_beside_the_steps_gives_every_input_the_retried_upload_gives() -> None:
    action = yaml.safe_load((BESIDE.parent / "action.yml").read_text())
    uploads = [step for step in action["runs"]["steps"] if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert {step["uses"] for step in uploads} == {"actions/upload-artifact@v4"}
    for step in uploads:
        assert {f"INPUT_{name.upper()}" for name in step["with"]} | {"INPUT_COMPRESSION-LEVEL"} == set(INPUTS)


@pytest.mark.feature("unit-coverage-upload-beside")
@pytest.mark.parametrize("how", ["failed", "hung", "never-started"])
def test_an_upload_that_does_not_arrive_is_left_to_the_retried_upload(tmp_path: Path, how: str) -> None:
    env, workspace = _runner(tmp_path), tmp_path / "workspace"
    if how == "hung":
        env["UPLOAD_SECONDS"] = "1"
    if how != "never-started":
        assert _beside(tmp_path, env, "start").returncode == 0
    if how == "failed":
        (workspace / "finish").write_text("1")
    taken = _beside(tmp_path, env, "take")
    assert taken.returncode == 0, taken.stderr
    assert (tmp_path / "output").read_text() == ""
    assert f"::warning title=Upload beside the steps::{ARTIFACT} did not arrive" in taken.stdout


@pytest.mark.feature("unit-coverage-upload-beside")
def test_a_unit_part_ends_with_its_coverage_handed_over_or_fails() -> None:
    steps = _steps()
    names = [step.get("name") for step in steps]
    start, take, retried = (steps[names.index(name)] for name in (START, TAKE, RETRIED))
    assert names.index("Check the coverage database") + 1 == names.index(START)
    assert names[-2:] == [TAKE, RETRIED]

    assert start["if"] == "matrix.python-version == '3.12'"
    assert start["continue-on-error"] is True
    assert start["with"]["github-token"] == "none"
    assert take["if"] == "${{ !cancelled() && steps.start-coverage.outcome != 'skipped' }}"
    assert retried["if"] == (
        "${{ !cancelled() && steps.start-coverage.outcome != 'skipped' "
        "&& steps.take-coverage.outputs.arrived != 'true' }}"
    )
    assert "continue-on-error" not in take and "continue-on-error" not in retried
    assert (start["id"], take["id"]) == ("start-coverage", "take-coverage")
    assert start["env"]["ARTIFACT"] == take["env"]["ARTIFACT"] == retried["with"]["name"]
    assert start["env"]["PATHS"] == retried["with"]["path"] == PATHS
    assert int(start["env"]["RETENTION_DAYS"]) == retried["with"]["retention-days"] == 7
