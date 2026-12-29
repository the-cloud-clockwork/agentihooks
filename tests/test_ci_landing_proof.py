import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())


@pytest.mark.feature("landing-proof")
def test_landing_runs_both_halves_in_parallel_with_existing_runners() -> None:
    jobs = workflow()["jobs"]
    for name in ("branch-type-gate", "branch-dead-code", "branch-own-rules", "landing-tests"):
        assert "inputs.proof == 'landing'" in jobs[name]["if"]
        assert not jobs[name].get("needs")
    tests = jobs["landing-tests"]
    assert tests["uses"] == jobs["tests-one"]["uses"]
    assert tests["with"]["pool"] == jobs["tests-one"]["with"]["pool"]
    assert '"job": "proofs/focused-tests"' in tests["with"]["command"]
    assert '"landing": true' in tests["with"]["command"]
    assert "inputs.tests" not in tests["with"]["command"]
    assert set(jobs["landing"]["needs"]) == {
        "branch-type-gate",
        "branch-dead-code",
        "branch-own-rules",
        "landing-tests",
    }
    assert "always()" in jobs["landing"]["if"]


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("failed", [None, "TYPE", "DEAD", "RULES", "TESTS", "ADMITTED"])
@pytest.mark.parametrize("state", ["failure", "skipped", "cancelled", ""])
def test_landing_verdict_refuses_every_incomplete_half(failed: str | None, state: str) -> None:
    step = workflow()["jobs"]["landing"]["steps"][0]
    values = {name: "success" for name in ("TYPE", "DEAD", "RULES", "TESTS")}
    values["ADMITTED"] = "true"
    if failed:
        values[failed] = state
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env={**os.environ, **values}, capture_output=True)
    assert (result.returncode == 0) == (failed is None)


@pytest.mark.feature("landing-proof")
def test_manifest_is_read_before_path_validation_and_cannot_use_dispatch_overrides() -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    names = [step.get("name") for step in steps]
    selected = steps[names.index("Read the landing regression selection")]
    assert names.index("Read the landing regression selection") < names.index("Require explicit test paths")
    assert selected["if"] == "github.event.inputs.proof == 'landing'"
    assert "tests/landing-set.txt" in selected["run"]
    assert "EXISTING_ONLY=false" in selected["run"]
    assert "TEST_PATHS=" in selected["run"]


@pytest.mark.feature("landing-proof")
def test_committed_landing_selection_is_explicit_existing_python_files() -> None:
    paths = (ROOT / "tests/landing-set.txt").read_text().splitlines()
    assert paths and len(paths) == len(set(paths))
    assert all(path.startswith("tests/") and path.endswith(".py") and (ROOT / path).is_file() for path in paths)
    assert "tests/profiles/test_doctrine_read.py" in paths
    assert "tests/test_ci_execution_authority.py" in paths
    assert "tests/test_ci_execution_compatibility.py" in paths


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize(
    "selection, good",
    [
        ("tests/test_one.py\n", True),
        ("", False),
        ("tests/missing.py\n", False),
        ("tests/test_one.py\ntests/test_one.py\n", False),
        ("tests/../test_one.py\n", False),
        ("tests/\n", False),
        ("tests/test_one.py::test_case\n", False),
    ],
)
def test_the_manifest_validation_runs_before_installation(tmp_path: Path, selection: str, good: bool) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    step = next(step for step in action["runs"]["steps"] if step.get("name") == "Read the landing regression selection")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_one.py").touch()
    (tests / "landing-set.txt").write_text(selection)
    target = tmp_path / "environment"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_ENV": str(target), "TEST_PATHS": "tests/", "EXISTING_ONLY": "true"},
        capture_output=True,
    )
    assert (result.returncode == 0) == good
    if good:
        assert target.read_text() == "TEST_PATHS=tests/test_one.py\nEXISTING_ONLY=false\n"


@pytest.mark.feature("landing-proof")
def test_the_five_minute_limit_uses_supported_composite_step_fields() -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    assert all("timeout-minutes" not in step for step in steps)
    selected = next(step for step in steps if step.get("name") == "Run selected tests")
    assert "limit=(timeout --kill-after=10s 5m)" in selected["run"]
    assert '"${limit[@]}" python' in selected["run"]
    assert selected["env"]["LANDING_PROOF"] == "${{ github.event.inputs.proof == 'landing' }}"
