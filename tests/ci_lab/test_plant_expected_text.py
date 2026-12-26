import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import ci_wiring
from scripts.ci_lab import plant_texts
from scripts.ci_lab.static_gates import REGISTRY, WORKFLOW, StaticGate, discover
from scripts.feature_checks import plant_expected_text
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
PLANTS = {path.stem: json.loads(path.read_text()) for path in sorted((ROOT / "tests/ci_lab/plants").glob("*.json"))}
RUFF = {"ruff check": ("check",), "ruff format": ("format", "--check")}
UNIT_SOURCES = {"unit/broken-batch": "scripts/ci_lab/run_tests.py", "unit/fail-once": "tests/ci_lab/fail_once.py"}


@pytest.fixture(scope="module")
def gates() -> list[StaticGate]:
    registry = json.loads((ROOT / REGISTRY).read_text())
    return list(discover((ROOT / WORKFLOW).read_text(), registry, ci_wiring.load(ROOT)))


def ruff_output(tool: str, spec: dict[str, Any], folder: Path) -> str:
    printed = ""
    for edit in spec["edits"]:
        if edit["path"].endswith(".py"):
            target = folder / Path(edit["path"]).name
            target.write_text((ROOT / edit["path"]).read_text().replace(edit["before"], edit["after"]))
            options = [*RUFF[tool], "--no-cache", "--config", str(ROOT / "pyproject.toml")]
            command = [sys.executable, "-m", "ruff", *options, str(target)]
            printed += subprocess.run(command, capture_output=True, text=True, check=False).stdout
    return printed


@pytest.mark.feature("lab-plant-expected-text")
@pytest.mark.parametrize("name", sorted(PLANTS))
def test_the_expected_text_of_a_planted_fault_is_text_its_check_prints(
    gates: list[StaticGate], tmp_path: Path, name: str
) -> None:
    spec = PLANTS[name]
    text = spec["reason"].partition(":")[0]
    planted = "\n".join(edit["after"] for edit in spec["edits"])
    played = [gate for gate in gates if spec["gate"] in (gate.name, gate.job)]
    assert bool(played) is (spec["gate"] not in UNIT_SOURCES)
    found = [message for gate in played for message in plant_texts.messages(ROOT, gate)]
    if not played:
        found = plant_texts.spoken((ROOT / UNIT_SOURCES[spec["gate"]]).read_text())
    tools = [tool for tool in RUFF if any(tool in gate.tools for gate in played)]
    assert plant_texts.printed(text, found, planted) or any(
        text in ruff_output(tool, spec, tmp_path) for tool in tools
    ), f"{name} expects {text!r}, which {spec['gate']} never prints"


@pytest.mark.feature("lab-plant-expected-text")
def test_the_fresh_session_check_tells_a_stale_text_from_a_printed_one() -> None:
    assert plant_expected_text.told_apart()
    assert fresh_proof.CHECKS["lab-plant-expected-text"] is plant_expected_text.told_apart
    with patch.object(plant_texts, "printed", return_value=True):
        assert not plant_expected_text.told_apart()
