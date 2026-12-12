from copy import deepcopy
from typing import Any

import pytest

from scripts import ci_wiring, gate_protected
from tests.test_gate_protected import _entry, _workflow

pytestmark = pytest.mark.unit


def _inherited(needs: list[str]) -> tuple[dict[str, Any], dict[str, Any], ci_wiring.Wiring]:
    base = _workflow()
    base["jobs"]["mutation-stats"] = {"runs-on": "ubuntu-latest"}
    for producer in needs:
        base["jobs"][producer] = {"runs-on": "ubuntu-latest"}
        base["jobs"]["gate"]["needs"].append(producer)
    base["jobs"]["mutation-baseline-cancel"] = {"runs-on": "ubuntu-latest", "needs": needs}
    config: ci_wiring.Wiring = {"not_gates": {"test.yml/mutation-baseline-cancel": _entry()}}
    if "mutation-stats" not in needs:
        config.get("not_gates", {})["test.yml/mutation-stats"] = _entry()
    return base, deepcopy(base), config


@pytest.mark.parametrize("needs", [None, [], ["unit"], ["mutation-stats"], ["mutation-plan", "unit"]])
@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_inherited_cancel_declaration_rejects_changed_unsupported_producers(needs: list[str] | None) -> None:
    base, head, config = _inherited(["mutation-plan"])
    if needs is None:
        head["jobs"]["mutation-baseline-cancel"].pop("needs")
    else:
        head["jobs"]["mutation-baseline-cancel"]["needs"] = needs
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, deepcopy(config))
    assert problems == ["test.yml/mutation-baseline-cancel runs on pull requests but is not a need of Gate — Required."]


@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_inherited_cancel_declaration_rejects_an_ungated_stats_producer() -> None:
    base, head, config = _inherited(["mutation-plan"])
    head["jobs"]["mutation-baseline-cancel"]["needs"] = ["mutation-plan", "mutation-stats"]
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, deepcopy(config))
    assert problems == ["test.yml/mutation-baseline-cancel runs on pull requests but is not a need of Gate — Required."]


@pytest.mark.parametrize("needs", [["mutation-plan"], ["mutation-plan", "mutation-stats"]])
@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_inherited_cancel_declaration_preserves_supported_producers(needs: list[str]) -> None:
    base, head, config = _inherited(needs)
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, deepcopy(config)) == []


@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_inherited_cancel_declaration_requires_a_gated_plan_in_both_revisions() -> None:
    base, head, config = _inherited(["mutation-plan"])
    for workflow in (base, head):
        workflow["jobs"]["gate"]["needs"].remove("mutation-plan")
        del workflow["jobs"]["mutation-plan"]
    problems = gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, deepcopy(config))
    assert problems == ["test.yml/mutation-baseline-cancel runs on pull requests but is not a need of Gate — Required."]


@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_inherited_cancel_declaration_preserves_other_job_fields_and_declaration_dates() -> None:
    base, head, config = _inherited(["mutation-plan"])
    head["jobs"]["mutation-baseline-cancel"]["timeout-minutes"] = 2
    head_config = deepcopy(config)
    head_config.get("not_gates", {})["test.yml/mutation-baseline-cancel"]["expires"] = "2027-01-01"
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, head_config) == []


@pytest.mark.feature("protected-grader-inherited-baseline-cancel")
def test_other_inherited_non_gate_declarations_keep_their_exemptions() -> None:
    base, head, config = _inherited(["mutation-plan"])
    for workflow in (base, head):
        workflow["jobs"]["report"] = {"runs-on": "ubuntu-latest", "needs": ["unit"]}
    config.get("not_gates", {})["test.yml/report"] = _entry()
    head["jobs"]["report"]["needs"] = ["lint"]
    assert gate_protected.grade({"test.yml": base}, config, {"test.yml": head}, deepcopy(config)) == []
