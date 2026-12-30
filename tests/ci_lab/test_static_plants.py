import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_wiring, dead_code, fastmcp_lint, size_limits
from scripts.ci_lab.scheduler import UNIT_JOBS
from scripts.ci_lab.static_gates import REGISTRY, STATIC_JOBS, WORKFLOW, StaticGate, discover
from tests.swarm.hold_discovery import tracked

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
PLANTS = ROOT / "tests" / "ci_lab" / "plants"
EXCLUSIONS = ROOT / "tests" / "ci_lab" / "static_gate_exclusions.json"
NEEDS = {"step env", "secret", "checkout", "earlier step", "docker", "network"}
UNSUPPLIED = {"step env"}


def gates() -> dict[str, StaticGate]:
    registry = json.loads((ROOT / REGISTRY).read_text())
    workflow = (ROOT / WORKFLOW).read_text()
    return {gate.name: gate for gate in discover(workflow, registry, ci_wiring.load(ROOT))}


def plants() -> dict[str, dict[str, Any]]:
    found = {path.stem: json.loads(path.read_text()) for path in sorted(PLANTS.glob("*.json"))}
    return {
        name: spec
        for name, spec in found.items()
        if spec["gate"] not in STATIC_JOBS and spec["gate"].partition("/")[0] in STATIC_JOBS
    }


def exclusions() -> dict[str, dict[str, Any]]:
    return json.loads(EXCLUSIONS.read_text())


def supplied(gate: StaticGate) -> bool:
    return not gate.missing


@pytest.mark.feature("lab-static-plant-proofs")
def test_every_discovered_static_gate_has_one_plant_or_one_exclusion() -> None:
    planted = [spec["gate"] for spec in plants().values()]
    assert len(planted) == len(set(planted))
    assert not set(planted) & set(exclusions())
    assert sorted({*planted, *exclusions()}) == sorted(gates())


@pytest.mark.feature("lab-static-plant-proofs")
def test_a_gate_plant_is_named_after_its_gate() -> None:
    expected = {name: name.replace(".", "/") for name in plants()}
    expected["lint.threshold-pins"] = "lint/pin-thresholds-floors-and-allowlists-against-the-base"
    expected["semgrep.charts.guard-rules"] = (
        "semgrep/charts/guard-rules-hold-on-their-fixtures-and-at-their-computed-floors"
    )
    assert {name: spec["gate"] for name, spec in plants().items()} == expected


@pytest.mark.feature("lab-static-plant-proofs")
def test_a_catalog_plant_outside_the_static_gates_is_a_unit_plant_named_after_its_gate() -> None:
    found = {path.stem: json.loads(path.read_text())["gate"] for path in sorted(PLANTS.glob("*.json"))}
    others = {name: gate for name, gate in found.items() if name not in plants() and gate not in STATIC_JOBS}
    assert others
    assert {name: gate.partition("/")[0] for name, gate in others.items()} == dict.fromkeys(others, UNIT_JOBS[0])
    assert {name: name.replace(".", "/") for name in others} == others


@pytest.mark.parametrize("name", sorted(plants()))
@pytest.mark.feature("lab-static-plant-proofs")
def test_a_gate_plant_edits_this_tree_once_per_edit(name: str) -> None:
    spec = plants()[name]
    assert spec["reason"]
    assert spec["edits"]
    for edit in spec["edits"]:
        assert tracked(ROOT / edit["path"], ROOT).read_text().count(edit["before"]) == 1
        assert edit["after"] != edit["before"]


@pytest.mark.feature("lab-static-plant-proofs")
def test_a_planted_gate_reads_only_the_lab_context() -> None:
    found = gates()
    assert [spec["gate"] for spec in plants().values() if not supplied(found[spec["gate"]])] == []


@pytest.mark.feature("lab-static-plant-proofs")
def test_an_exclusion_names_what_the_lab_lacks() -> None:
    for entry in exclusions().values():
        assert entry["reason"]
        assert entry["needs"]
        assert set(entry["needs"]) <= NEEDS
    unsupplied = {name for name, gate in gates().items() if not supplied(gate)}
    assert unsupplied == {name for name, entry in exclusions().items() if UNSUPPLIED & set(entry["needs"])}


@pytest.mark.feature("lab-dead-code-plant-reported")
def test_the_dead_code_plant_adds_a_function_the_dead_code_gate_reports_on_this_tree(tmp_path: Path) -> None:
    """The gate counts a name as used by the files that hold it, so the others of this tree are left out."""
    [edit] = plants()["lint.hold-dead-code-in-hooks-and-scripts"]["edits"]
    [planted] = re.findall(r"def (\w+)\(", edit["after"].removesuffix(edit["before"]))
    names = [path.relative_to(ROOT).as_posix() for path in size_limits.files(ROOT)]
    for name in names:
        source = (ROOT / name).read_bytes() if name.startswith(dead_code.SCOPE) else b""
        if name == edit["path"] or planted.encode() in source:
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source)
    target = tmp_path / edit["path"]
    target.write_text(target.read_text().replace(edit["before"], edit["after"]))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", "--", "."], check=True)

    found = dead_code.hits(tmp_path).get(edit["path"], [])

    assert [line for line in found if f"unused function '{planted}'" in line] != []


@pytest.mark.feature("lab-fastmcp-plant-reported")
def test_the_fastmcp_plant_turns_the_source_contract_gate_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = plants()["lint.hold-the-fastmcp-source-contract"]
    [edit] = spec["edits"]
    target = tmp_path / edit["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (ROOT / edit["path"]).read_text()
    target.write_text(source)
    assert fastmcp_lint.main(["--root", str(tmp_path)]) == 0
    capsys.readouterr()

    target.write_text(source.replace(edit["before"], edit["after"]))

    assert fastmcp_lint.main(["--root", str(tmp_path)]) == 1
    assert "FastMCP requires mask_error_details=True" in capsys.readouterr().out
