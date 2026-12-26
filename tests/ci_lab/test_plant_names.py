import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.ci_lab import plant_names, plant_proofs
from scripts.feature_checks import plant_name_refused
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("lab-plants-proof-job")
@pytest.mark.parametrize(
    ("requested", "planned"),
    [
        ("", ["lint", "gate-script"]),
        (" \n", ["lint", "gate-script"]),
        ("lint.format-check", ["lint.format-check"]),
        (
            "semgrep.gates.rule-exceptions-only-shrink  lint\nlint",
            ["semgrep.gates.rule-exceptions-only-shrink", "lint"],
        ),
    ],
)
def test_the_plan_names_each_requested_plant_once_and_the_two_static_plants_when_none_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requested: str, planned: list[str]
) -> None:
    monkeypatch.chdir(ROOT)
    output = tmp_path / "output"
    assert plant_names.main({"PLANTS": requested, "GITHUB_OUTPUT": str(output)}) == 0
    [line] = output.read_text().splitlines()
    name, _, value = line.partition("=")
    assert (name, json.loads(value)) == ("matrix", {"plant": planned})


@pytest.mark.feature("lab-plants-proof-job")
def test_the_plan_refuses_every_unknown_plant_by_name_and_plans_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    output = tmp_path / "output"
    environ = {"PLANTS": "lint no-such-plant ../plants/lint", "GITHUB_OUTPUT": str(output)}
    assert plant_names.main(environ) == 1
    refusal = capsys.readouterr().err
    assert "no-such-plant, ../plants/lint" in refusal
    assert not output.exists()


@pytest.mark.feature("lab-plants-proof-job")
def test_the_plan_accepts_every_plant_of_the_catalogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    names = sorted(path.stem for path in (ROOT / plant_proofs.CATALOG).glob("*.json"))
    assert len(names) > 2
    output = tmp_path / "output"
    assert plant_names.main({"PLANTS": " ".join(names), "GITHUB_OUTPUT": str(output)}) == 0
    assert json.loads(output.read_text().partition("=")[2]) == {"plant": names}


@pytest.mark.feature("lab-plants-proof-job")
def test_the_plan_command_runs_with_the_standard_library_alone(tmp_path: Path) -> None:
    source = ROOT.parent if ROOT.name == "mutants" else ROOT
    output = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.ci_lab.plant_names"],
        cwd=source,
        env={"PATH": os.environ["PATH"], "PLANTS": "lint.lint-check", "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert output.read_text() == 'matrix={"plant": ["lint.lint-check"]}\n'


@pytest.mark.feature("lab-plants-proof-job")
def test_the_fresh_session_check_fails_once_an_unknown_name_passes_or_the_default_changes() -> None:
    check = plant_name_refused.refused_by_name
    assert fresh_proof.CHECKS["lab-plant-unknown-name-refused"] is check
    assert check()
    with patch.object(plant_names, "main", return_value=0):
        assert not check()
    with patch.object(plant_names, "main", return_value=1):
        assert not check()
    with patch.object(plant_names, "STATIC", ("lint",)):
        assert not check()
