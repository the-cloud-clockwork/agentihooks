from pathlib import Path
from shutil import copy2

import pytest

from scripts.swarm import fresh_proof


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = Path(__file__).resolve().parents[2]
    for name in (
        ".github/workflows/test.yml",
        ".github/workflows/proofs.yml",
        ".github/workflows/dev-short.yml",
        ".github/jobs/proofs/focused-tests/action.yml",
        "scripts/ci_test_plugins.py",
        "scripts/__init__.py",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(root / name, target)
    return tmp_path


@pytest.mark.feature("proofs-same-plugins")
def test_installed_plugin_check_tracks_the_full_command(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh_proof, "SOURCE", checkout)
    check = fresh_proof.CHECKS["proofs-same-plugins"]
    assert check() is True
    workflow = checkout / ".github/workflows/test.yml"
    workflow.write_text(workflow.read_text().replace("-p no:anyio", "-p no:anyio -p no:parity_sentinel"))
    assert check() is True


@pytest.mark.feature("proofs-same-plugins")
@pytest.mark.parametrize(
    "broken",
    [
        "former-action",
        "missing-reader",
        "one-route",
        "proofs-route",
        "dev-route",
        "timeout-limit",
        "timeout-method",
        "timeout-evidence",
    ],
)
def test_installed_plugin_check_refuses_divergent_commands(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    monkeypatch.setattr(fresh_proof, "SOURCE", checkout)
    if broken == "former-action":
        action = checkout / ".github/jobs/proofs/focused-tests/action.yml"
        action.write_text(action.read_text().replace(' "${plugins[@]}"', ""))
    elif broken == "missing-reader":
        (checkout / "scripts/ci_test_plugins.py").write_text("raise SystemExit(1)\n")
    elif broken.startswith("timeout-"):
        action = checkout / ".github/jobs/proofs/focused-tests/action.yml"
        command = action.read_text()
        if broken == "timeout-evidence":
            command = command.replace(
                'read -r -a plugins <<< "$plugin_args"',
                'read -r -a plugins <<< "${plugin_args//-p tests.ci_leg_evidence/}"',
            )
        else:
            option = "--timeout=0" if broken == "timeout-limit" else "--timeout-method=signal"
            command = command.replace('"${plugins[@]}"', f'"${{plugins[@]}}" {option}')
        action.write_text(command)
    elif broken == "one-route":
        workflow = checkout / ".github/workflows/proofs.yml"
        workflow.write_text(workflow.read_text().replace('"job": "proofs/focused-tests"', '"job": "proofs/tests-plan"'))
    else:
        name = "proofs" if broken == "proofs-route" else "dev-short"
        workflow = checkout / f".github/workflows/{name}.yml"
        workflow.write_text(workflow.read_text().replace("./.github/jobs/proofs/focused-tests", "./other-action"))
    assert fresh_proof.CHECKS["proofs-same-plugins"]() is False
