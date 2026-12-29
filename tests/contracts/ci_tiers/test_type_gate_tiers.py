import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from scripts import ci_budget, ci_wiring
from scripts.ci_lab import static_gates
from tests.contracts.ci_tiers.test_workflow import enabled

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/test.yml"
GRADING_STEP = "Hold the strict type checker's errors per file to the base baseline"


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


@pytest.mark.feature("type-gate-split-by-tier")
def test_the_type_gate_grading_step_sets_direct_importers_on_itself_not_the_job() -> None:
    jobs = _jobs()
    grade = next(step for step in jobs["type-gate"]["steps"] if step.get("name") == GRADING_STEP)
    assert grade.get("env", {}).get("TYPE_GATE_DIRECT_IMPORTERS") == "1"
    assert "TYPE_GATE_DIRECT_IMPORTERS" not in jobs["type-gate"].get("env", {})


@pytest.mark.feature("proofs-type-gate-on-a-branch")
@pytest.mark.feature("landing-proof")
def test_the_type_gate_proof_grades_a_branch_as_the_pull_request_job_does() -> None:
    proofs = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    job = proofs["jobs"]["branch-type-gate"]
    assert "type-gate" not in proofs["jobs"]
    assert "type-gate" in proofs[True]["workflow_dispatch"]["inputs"]["proof"]["options"]
    assert job["if"] == "inputs.proof == 'type-gate' || inputs.proof == 'landing'"
    steps = {step.get("name"): step for step in job["steps"]}
    required = {step.get("name"): step for step in _jobs()["type-gate"]["steps"]}
    assert steps[GRADING_STEP]["env"] == required[GRADING_STEP]["env"]
    grade = steps[GRADING_STEP]["run"].splitlines()
    assert grade == ['cd "$RUNNER_TEMP/grader"', required[GRADING_STEP]["run"].splitlines()[-1]]
    assert steps["Install dependencies"]["run"] == required["Install dependencies"]["run"]
    assert steps["Check out dev's grader and the merge base with dev"]["run"].splitlines() == [
        'git worktree add --detach "$RUNNER_TEMP/grader" origin/dev',
        'git worktree add --detach "$RUNNER_TEMP/base" "$(git merge-base origin/dev HEAD)"',
    ]
    assert "inputs.base" not in json.dumps(job)


@pytest.mark.feature("type-gate-split-by-tier")
def test_no_workflow_writes_or_uploads_the_type_error_counts() -> None:
    found: list[tuple[str, str]] = []
    for path in sorted((ROOT / ".github").rglob("*.yml")):
        document = yaml.safe_load(path.read_text())
        if not isinstance(document, dict):
            continue
        for owner in (*document.get("jobs", {}).values(), document.get("runs", {})):
            for step in owner.get("steps", []):
                if "--measured" in step.get("run", "") or step.get("with", {}).get("name") == "type-baseline":
                    found.append((path.relative_to(ROOT).as_posix(), step["name"]))
    assert found == []


@pytest.mark.feature("proofs-type-gate-on-a-branch")
@pytest.mark.parametrize(("own_commit", "code"), [(False, 1), (True, 0)])
def test_the_type_gate_proof_refuses_a_head_that_is_already_on_dev(tmp_path: Path, own_commit: bool, code: int) -> None:
    proofs = yaml.safe_load((ROOT / ".github/workflows/proofs.yml").read_text())
    names = [step.get("name") for step in proofs["jobs"]["branch-type-gate"]["steps"]]
    refusal = names.index("Refuse a head that is already on dev")
    assert refusal < names.index("Install dependencies")
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "dev"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/dev", "HEAD"], check=True)
    if own_commit:
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "own"], check=True)
    script = proofs["jobs"]["branch-type-gate"]["steps"][refusal]["run"]
    ran = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert ran.returncode == code
    assert ("gh workflow run proofs.yml --ref <branch> -f proof=type-gate" in ran.stdout) is not own_commit


@pytest.mark.feature("type-gate-split-by-tier")
def test_the_lab_discovers_the_same_direct_importers_scope_from_the_grading_step() -> None:
    gates = static_gates.discover(WORKFLOW.read_text(), reusable=ci_wiring.load(ROOT))
    gate = next(gate for gate in gates if gate.job == "type-gate" and gate.step == GRADING_STEP)
    assert ("TYPE_GATE_DIRECT_IMPORTERS", "1") in gate.env


def test_the_whole_tree_type_check_runs_from_the_checked_out_tree_on_a_push_to_dev() -> None:
    jobs = _jobs()
    tree = jobs["type-gate-tree"]
    assert any(step.get("run") == "python -m scripts.type_gate --tree" for step in tree["steps"])
    skipped = {"admission": SimpleNamespace(result="skipped")}
    for event in ("pull_request", "merge_group"):
        assert not enabled(tree["if"], event, skipped)
    admitted = {"admission": SimpleNamespace(result="success")}
    refused = {"admission": SimpleNamespace(result="failure")}
    assert enabled(tree["if"], "workflow_dispatch", admitted)
    assert not enabled(tree["if"], "workflow_dispatch", refused)


def test_the_whole_tree_type_check_gates_promotion_but_not_gate_required() -> None:
    jobs = _jobs()
    assert "type-gate-tree" in jobs["promotion-ready"]["needs"]
    assert "type-gate-tree" in jobs["promote"]["needs"]
    assert "needs.type-gate-tree.result == 'success'" in jobs["promotion-ready"]["if"]
    assert "needs.type-gate-tree.result == 'success'" in jobs["promote"]["if"]
    assert "type-gate-tree" not in jobs["gate-required"]["needs"]


def test_the_whole_tree_type_check_s_runner_class_and_budget_are_registered() -> None:
    classes = json.loads((ROOT / ".github/runner-classes.json").read_text())
    assert classes["test.yml/type-gate-tree"] == classes["test.yml/type-gate"]
    assert ci_budget.BUDGETS["type-gate-tree"] >= ci_budget.BUDGETS["type-gate"]
