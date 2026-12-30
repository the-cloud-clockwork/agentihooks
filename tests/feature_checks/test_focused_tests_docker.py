from pathlib import Path
from shutil import copy2

import pytest
import yaml

from scripts.swarm import fresh_proof

NAME = "focused-tests-refuse-docker-before-install"
ACTION = ".github/jobs/proofs/focused-tests/action.yml"


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(__file__).resolve().parents[2]
    for name in (
        ACTION,
        "scripts/__init__.py",
        "scripts/gh_config.py",
        "scripts/gh_audit.py",
        "scripts/ci_proof_legs.py",
        "scripts/ci_proof_outcome.py",
        "scripts/ci_test_helpers.py",
        "scripts/ci_mutation/__init__.py",
        "scripts/ci_mutation/browser.py",
        "scripts/ci_mutation/scope.py",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(root / name, target)
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    return tmp_path


@pytest.mark.feature("focused-docker-session-check")
def test_registered_check_proves_the_carried_refusal(checkout: Path) -> None:
    assert NAME in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[NAME]()


@pytest.mark.parametrize("broken", ["missing", "late", "condition", "command", "continue", "continue-expression"])
@pytest.mark.feature("focused-docker-session-check")
def test_check_refuses_an_unguarded_install(checkout: Path, broken: str) -> None:
    path = checkout / ACTION
    action = yaml.safe_load(path.read_text())
    steps = action["runs"]["steps"]
    guard = next(step for step in steps if step.get("name") == "Refuse Docker tests before installation")
    if broken == "missing":
        steps.remove(guard)
    elif broken == "late":
        steps.remove(guard)
        steps.append(guard)
    elif broken == "condition":
        guard["if"] = "github.event.inputs.proof == 'tests-docker'"
    elif broken.startswith("continue"):
        guard["continue-on-error"] = True if broken == "continue" else "${{ always() }}"
    else:
        guard["run"] = "true"
    path.write_text(yaml.safe_dump(action))
    assert NAME in fresh_proof.CHECKS
    assert not fresh_proof.CHECKS[NAME]()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("return refuse_docker(os.environ)", "return 0"),
        ("proof=tests-docker", "proof=tests"),
        ('"--ref",', '"--wrong-ref",'),
        ("f\"tests={' '.join(docker)}\"", '"tests=tests/plain.py::test_plain"'),
        ("if not docker:", "if True:"),
    ],
)
@pytest.mark.feature("focused-docker-session-check")
def test_check_executes_the_helper_and_checks_its_guidance(checkout: Path, old: str, new: str) -> None:
    helper = checkout / "scripts/ci_proof_legs.py"
    code = helper.read_text()
    assert old in code
    helper.write_text(code.replace(old, new))
    assert NAME in fresh_proof.CHECKS
    assert not fresh_proof.CHECKS[NAME]()
