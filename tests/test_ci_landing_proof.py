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
    names = ("branch-type-gate", "branch-dead-code", "branch-own-rules", "landing-tests", "landing-session-tests")
    for name in names:
        assert "inputs.proof == 'landing'" in jobs[name]["if"]
        assert not jobs[name].get("needs")
    for leg, name in enumerate(("landing-tests", "landing-session-tests"), 1):
        tests = jobs[name]
        assert tests["uses"] == jobs["tests-one"]["uses"]
        assert tests["with"]["pool"] == jobs["tests-one"]["with"]["pool"]
        assert '"job": "proofs/focused-tests"' in tests["with"]["command"]
        assert '"landing": true' in tests["with"]["command"]
        assert '"minutes": 15' in tests["with"]["command"]
        assert f'"leg": {leg}' in tests["with"]["command"]
        assert "inputs.tests" not in tests["with"]["command"]
    assert set(jobs["landing"]["needs"]) == set(names)
    assert "always()" in jobs["landing"]["if"]


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize(
    "failed", [None, "TYPE", "DEAD", "RULES", "TESTS", "ADMITTED", "SESSION_TESTS", "SESSION_ADMITTED"]
)
@pytest.mark.parametrize("state", ["failure", "skipped", "cancelled", "timed_out", ""])
def test_landing_verdict_refuses_every_incomplete_half(failed: str | None, state: str) -> None:
    step = workflow()["jobs"]["landing"]["steps"][0]
    assert step["env"]["SESSION_TESTS"] == "${{ needs.landing-session-tests.result }}"
    assert step["env"]["SESSION_ADMITTED"] == "${{ needs.landing-session-tests.outputs.authoritative }}"
    values = {name: "success" for name in ("TYPE", "DEAD", "RULES", "TESTS", "SESSION_TESTS")}
    values["ADMITTED"] = values["SESSION_ADMITTED"] = "true"
    if failed:
        values[failed] = state
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env={**os.environ, **values}, capture_output=True)
    assert (result.returncode == 0) == (failed is None)


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("dev", ["true", "false", ""])
@pytest.mark.parametrize("failed", ["TYPE", "DEAD", "RULES", "TESTS", "ADMITTED", "SESSION_TESTS", "SESSION_ADMITTED"])
def test_only_a_run_of_dev_itself_needs_no_type_gate(dev: str, failed: str) -> None:
    step = workflow()["jobs"]["landing"]["steps"][0]
    assert step["env"]["ON_DEV"] == "${{ github.ref == 'refs/heads/dev' }}"
    values = {name: "success" for name in ("TYPE", "DEAD", "RULES", "TESTS", "SESSION_TESTS")}
    values |= {"ADMITTED": "true", "SESSION_ADMITTED": "true", "ON_DEV": dev, failed: "failure"}
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env={**os.environ, **values}, capture_output=True)
    assert (result.returncode == 0) == (dev == "true" and failed == "TYPE")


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
        ("tests/test_one.py\ntests/swarm/test_fresh_proof.py\n", True),
        ("tests/test_one.py\n", False),
        ("tests/swarm/test_fresh_proof.py\n", False),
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
    (tests / "swarm").mkdir()
    (tests / "swarm/test_fresh_proof.py").touch()
    (tests / "landing-set.txt").write_text(selection)
    target = tmp_path / "environment"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_ENV": str(target), "TEST_PATHS": "tests/", "EXISTING_ONLY": "true", "TEST_LEG": "1"},
        capture_output=True,
    )
    assert (result.returncode == 0) == good
    if good:
        assert target.read_text() == "TEST_PATHS=tests/test_one.py\nEXISTING_ONLY=false\n"


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("leg", ["1", "2", "", "3"])
def test_landing_jobs_cover_the_full_selection_once(tmp_path: Path, leg: str) -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    step = next(step for step in action["runs"]["steps"] if step.get("name") == "Read the landing regression selection")
    target = tmp_path / "environment"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=ROOT,
        env={**os.environ, "GITHUB_ENV": str(target), "TEST_LEG": leg, "TEST_PATHS": "tests/"},
        capture_output=True,
    )
    assert (result.returncode == 0) == (leg in {"1", "2"})
    if leg in {"1", "2"}:
        selected = target.read_text().splitlines()[0].removeprefix("TEST_PATHS=").split()
        manifest = (ROOT / "tests/landing-set.txt").read_text().splitlines()
        fresh = "tests/swarm/test_fresh_proof.py"
        assert fresh in manifest
        assert selected == ([fresh] if leg == "2" else [path for path in manifest if path != fresh])
        assert target.read_text().splitlines()[1] == "EXISTING_ONLY=false"


@pytest.mark.feature("landing-proof")
def test_the_five_minute_limit_uses_supported_composite_step_fields() -> None:
    action = yaml.safe_load((ROOT / ".github/jobs/proofs/focused-tests/action.yml").read_text())
    steps = action["runs"]["steps"]
    assert all("timeout-minutes" not in step for step in steps)
    selected = next(step for step in steps if step.get("name") == "Run selected tests")
    assert "limit=(timeout --kill-after=10s 5m)" in selected["run"]
    assert '"${limit[@]}" python' in selected["run"]
    assert selected["env"]["LANDING_PROOF"] == "${{ github.event.inputs.proof == 'landing' }}"
