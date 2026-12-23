"""The protected grader admits the branch lane checkout that holds exactly the files its grader imports."""

import copy

import pytest
import yaml

from scripts import gate_protected
from tests.test_gate_protected import _ROOT, _SPARSE, _shallow_preflight

pytestmark = pytest.mark.unit
TOOLS = "/.github/ci-tools/\n"
IMPORTS = (
    "/scripts/ci_runner_trust.py\n/scripts/ci_executor/__init__.py\n/scripts/ci_executor/authority.py\n"
    "/scripts/ci_executor/budgets.py\n/scripts/ci_executor/carriers.py\n/scripts/ci_executor/digests.py\n"
    "/scripts/ci_executor/fixture.py\n/scripts/ci_executor/services.py\n/scripts/ci_executor/state.py\n"
    "/scripts/ci_executor/steps.py\n/scripts/ci_executor/transfer.py\n"
)
REFUSED = ["The head changes or removes the trusted branch lane preflight."]


@pytest.mark.feature("protected-grader-admits-lane-grader-imports")
@pytest.mark.parametrize("fault", [None, "wider", "short", "history", "other_tools"])
@pytest.mark.parametrize("back", [False, True])
def test_the_required_grader_admits_the_checkout_of_exactly_the_lane_grader_imports(
    fault: str | None, back: bool
) -> None:
    old = _shallow_preflight(yaml.safe_load((_ROOT / ".github/workflows/branch-lanes.yml").read_text()))
    new = copy.deepcopy(old)
    old["jobs"]["grade"]["steps"][0]["with"]["sparse-checkout"] = _SPARSE + TOOLS
    new["jobs"]["grade"]["steps"][0]["with"]["sparse-checkout"] = _SPARSE + IMPORTS + TOOLS
    base, head = (new, old) if back else (old, new)
    checkout = head["jobs"]["grade"]["steps"][0]["with"]
    if fault == "wider":
        checkout["sparse-checkout"] += "/scripts/\n"
    elif fault == "short":
        checkout["sparse-checkout"] = checkout["sparse-checkout"].replace("/scripts/ci_branch_lanes.py\n", "")
    elif fault == "history":
        checkout["fetch-depth"] = 0
    elif fault == "other_tools":
        checkout["sparse-checkout"] = checkout["sparse-checkout"].replace("ci-tools", "actions")
    found = gate_protected._preflight_problems({"branch-lanes.yml": base}, {"branch-lanes.yml": head})
    assert found == ([] if fault is None else REFUSED)
