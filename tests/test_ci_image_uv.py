import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.carried_jobs import carried, is_carried

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/setup-uv/action.yml"


@pytest.mark.feature("ci-image-uv")
def test_self_hosted_uv_callers_use_the_shared_action() -> None:
    violations = []
    callers = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        if path.name in {"equivalence.yml", "executor-recipes-proof.yml"}:
            continue
        workflow = carried(yaml.safe_load(path.read_text()))
        for name, job in workflow["jobs"].items():
            if "anton-oss" not in str(job.get("runs-on", "")) and not is_carried(job):
                continue
            for step in job.get("steps", []):
                uses = step.get("uses", "")
                if uses.startswith("astral-sh/setup-uv"):
                    violations.append(f"{path.name}:{name}")
                if uses.endswith("/.github/actions/setup-uv"):
                    callers += 1
    tick = yaml.safe_load((ROOT / ".github/actions/tick-scale/action.yml").read_text())
    assert any(s.get("uses", "").endswith("/.github/actions/setup-uv") for s in tick["runs"]["steps"])
    for path in sorted((ROOT / ".github/actions").glob("*/action.yml")):
        action = yaml.safe_load(path.read_text())
        for step in action.get("runs", {}).get("steps", []):
            if step.get("uses", "").startswith("astral-sh/setup-uv"):
                assert path == ACTION
                assert step["if"] == "runner.environment != 'self-hosted'"
    assert not violations, violations
    assert callers >= 38


@pytest.mark.feature("writer-lock-scenario-uses-image-uv")
def test_announced_writer_lock_scenario_takes_uv_from_the_runner_image() -> None:
    registry = json.loads((ROOT / "tests/registry/FROZEN_GATES.json").read_text())
    blob = registry[".github/workflows/writer-lock.yml"][-1]
    workflow = yaml.safe_load((ROOT / "tests/registry/FROZEN_CANDIDATES" / blob).read_text())
    scenario = workflow["jobs"]["scenario"]
    assert scenario["runs-on"] == "${{ needs.lab-admission.outputs.standard }}"
    steps = scenario["steps"]
    assert not [step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv")]
    setup = next(step for step in steps if step.get("uses") == "./.github/actions/setup-uv")
    checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
    assert steps.index(checkout) < steps.index(setup)
    assert setup["with"] == {
        "version": "0.12.23",
        "checksum": "9167d72b3319674b6303c4cbe071854bba13ebdf3d76b1a7cbdc175471fb66d6",
        "enable-cache": False,
    }


@pytest.mark.feature("ci-image-uv")
def test_replay_head_gets_uv_from_the_workflow_revision() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/tick-equivalence.yml").read_text())
    steps = workflow["jobs"]["tick-equivalence"]["steps"]
    checkout = next(s for s in steps if s.get("name") == "Take uv setup from the workflow revision")
    assert checkout["uses"] == "actions/checkout@v4"
    assert checkout["with"] == {
        "path": ".workflow-revision",
        "ref": "${{ github.workflow_sha }}",
        "sparse-checkout": ".github/actions/setup-uv",
    }
    setup = next(s for s in steps if s.get("name") == "Set up uv")
    assert setup["uses"] == "./.workflow-revision/.github/actions/setup-uv"
    assert steps.index(checkout) < steps.index(setup)


@pytest.mark.feature("ci-image-uv")
def test_shared_uv_downloads_only_on_hosted_runners() -> None:
    action = yaml.safe_load(ACTION.read_text())
    image, hosted = action["runs"]["steps"]
    assert image["if"] == "runner.environment == 'self-hosted'"
    assert hosted["if"] == "runner.environment != 'self-hosted'"
    assert hosted["uses"] == "astral-sh/setup-uv@v10.2.0"
    assert hosted["with"]["version"] == "${{ inputs.version }}"
    assert hosted["with"]["checksum"] == "${{ inputs.checksum }}"
    assert hosted["with"]["enable-cache"] is False


@pytest.mark.parametrize("location", ["image", "path"])
@pytest.mark.parametrize(
    "reported,status",
    [
        (None, 0),
        ("uv 0.12.23", 0),
        ("uv 0.12.23 (x86_64-unknown-linux-gnu)", 0),
        ("uv 0.12.22", 0),
        ("uv 0.12.230", 0),
        ("uv 0.12.23", 1),
    ],
)
@pytest.mark.feature("ci-image-uv")
def test_image_uv_checks_the_exact_version(tmp_path: Path, reported: str | None, status: int, location: str) -> None:
    action = yaml.safe_load(ACTION.read_text())
    image = action["runs"]["steps"][0]
    directory = tmp_path / (".local/bin" if location == "image" else "bin")
    directory.mkdir(parents=True)
    binary = directory / "uv"
    if reported is not None:
        binary.write_text(f"#!/bin/sh\nprintf '%s\\n' '{reported}'\nexit {status}\n")
        binary.chmod(0o755)
    output = tmp_path / "path"
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c", image["run"]],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "PATH": str(tmp_path / "bin"),
            "UV_VERSION": "0.12.23",
            "GITHUB_PATH": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    expected = reported is not None and reported.split()[:2] == ["uv", "0.12.23"] and status == 0
    assert (result.returncode == 0) == expected, result.stderr
    assert output.exists() == expected
    if expected:
        assert output.read_text().strip() == str(directory)
