from pathlib import Path
from shutil import copy2

import pytest

from scripts.swarm import fresh_proof

ACTION = ".github/jobs/proofs/focused-tests/action.yml"


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = Path(__file__).resolve().parents[2]
    for name in (".github/workflows/test.yml", ACTION, "scripts/ci_test_plugins.py", "scripts/__init__.py"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(root / name, target)
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    return tmp_path


@pytest.mark.feature("coverage-loss-proof-on-dev")
def test_the_check_holds_when_the_proof_reads_the_gate_options(checkout: Path) -> None:
    assert fresh_proof.CHECKS["coverage-proof-gate-options"]() is True


@pytest.mark.feature("coverage-loss-proof-on-dev")
@pytest.mark.parametrize("broken", ["written-copy", "written-reruns", "missing-reader"])
def test_the_check_refuses_a_proof_with_options_of_its_own(checkout: Path, broken: str) -> None:
    action = checkout / ACTION
    if broken == "missing-reader":
        (checkout / "scripts/ci_test_plugins.py").write_text("raise SystemExit(1)\n")
    elif broken == "written-reruns":
        text = action.read_text()
        assert "${BASH_REMATCH[0]}" in text
        action.write_text(text.replace("${BASH_REMATCH[0]}", "--reruns 2"))
    else:
        text = action.read_text()
        before, found, after = text.partition("python -m scripts.ci_test_plugins --gate-env")
        assert found
        action.write_text(f"{before}echo 'PYTEST_ADDOPTS=--cov-context=test'{after}")
    assert fresh_proof.CHECKS["coverage-proof-gate-options"]() is False
