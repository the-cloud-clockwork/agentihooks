from pathlib import Path

import pytest
import yaml

from scripts import gate_protected
from tests.test_gate_protected import _POLICY, _anton_reuse, _protected_pair

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("gate-removes-unreachable-push-reuse")
@pytest.mark.parametrize("weakened", [False, True])
def test_dispatch_reuse_removes_only_unreachable_evidence_steps(weakened: bool) -> None:
    base, head = _protected_pair()
    job = _anton_reuse()
    job["if"] = "github.event_name != 'merge_group' && github.event_name != 'pull_request'"
    job["steps"] = [
        step
        for step in job["steps"]
        if step.get("name") not in {"Mint the tcc main ci App token", "Fetch the evidence of recent passed runs"}
    ]
    if weakened:
        decision = next(step for step in job["steps"] if step.get("id") == "decision")
        decision["run"] += "true\n"
    head["jobs"]["reuse"] = job
    problems = gate_protected.grade({"test.yml": base}, {}, {"test.yml": head}, {}, _POLICY)
    assert bool(problems) == weakened, problems


@pytest.mark.feature("gate-removes-unreachable-push-reuse")
def test_tests_has_no_push_trigger_or_push_only_steps_or_unit_copy_paths() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    assert set(workflow.get("on", workflow.get(True))) == {"pull_request", "merge_group", "workflow_dispatch"}
    for name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            condition = step.get("if", "")
            assert not (
                "github.event_name == 'push'" in condition
                and "||" not in condition
                and "github.event_name == 'workflow_dispatch'" not in condition
            ), (name, step)
    text = (ROOT / ".github/workflows/test.yml").read_text()
    for obsolete in ("ci_dev_reuse", "ci_unit_copy", "UNIT_SOURCE", "outputs.source", "outputs.queue_legs"):
        assert obsolete not in text
    assert not (ROOT / "scripts/ci_dev_reuse.py").exists()
    assert not (ROOT / "scripts/ci_unit_copy.py").exists()
