import copy
import importlib
import json
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from scripts import ci_branch_lanes, ci_runner_trust

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DEV = "refs/heads/dev"
MERGE_BUDGET = "${{ github.event_name == 'merge_group' && 42 || 60 }}"
DEV_BUDGET = "${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' && 90 || 60 }}"
STEP_BUDGET = "${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' && 75 || 45 }}"


@pytest.mark.feature("protected-execution-budget-carrier")
def test_installed_deadlines_and_parallel_callers_are_preserved() -> None:
    contract = ci_runner_trust.executor_contract()
    assert contract["jobs"]["admission"]["timeout-minutes"] == 5
    assert contract["jobs"]["execute"]["timeout-minutes"] == 60
    assert "concurrency" not in contract
    assert all("concurrency" not in job for job in contract["jobs"].values())
    assert ci_branch_lanes.protected_executor(contract)
    workflow: dict[str, Any] = {
        "name": "Independent recipe calls",
        "on": {"pull_request": {}, "merge_group": {}},
        "concurrency": {
            "group": "${{ github.workflow }}-${{ github.event_name == 'merge_group' && github.run_id || github.ref }}",
            "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
        },
        "jobs": {
            name: {
                "uses": ci_runner_trust.EXECUTOR,
                "with": {"pool": "standard", "command": "python -V"},
                "secrets": "inherit",
                "strategy": {"fail-fast": False, "max-parallel": 2, "matrix": {"part": [1, 2]}},
                "concurrency": {
                    "group": name + "-${{ github.run_id }}-${{ matrix.part }}",
                    "cancel-in-progress": False,
                },
            }
            for name in ("first", "second")
        },
    }
    before = copy.deepcopy(workflow)
    assert ci_runner_trust.check({"independent.yml": workflow}) == []
    assert workflow == before


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize("minutes", [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 16, 20, 22, 25, 26, 30, 40, 45, 60, 120])
def test_fixed_recipe_budgets_keep_their_actual_bound(minutes: int) -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    bound = policy.parse_budget(minutes)
    assert bound == policy.Budget(minutes)
    assert bound.resolve("pull_request", "refs/pull/1/merge") == minutes
    assert bound.expression() == minutes


@pytest.mark.feature("protected-execution-budget-carrier")
def test_missing_recipe_budget_has_a_bounded_default() -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    assert policy.parse_budget(None) == policy.Budget(60)
    assert policy.parse_budget(None).expression() == 60


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize(
    "event,ref", [("pull_request", DEV), ("push", DEV), ("push", "refs/heads/main"), ("merge_group", DEV)]
)
def test_protected_event_budgets_resolve_before_runner_allocation(event: str, ref: str) -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    merge = policy.parse_budget(MERGE_BUDGET)
    job = policy.parse_budget(DEV_BUDGET)
    step = policy.parse_budget(STEP_BUDGET)
    assert merge.resolve(event, ref) == (42 if event == "merge_group" else 60)
    assert job.resolve(event, ref) == (90 if event == "push" and ref == DEV else 60)
    assert step.resolve(event, ref) == (75 if event == "push" and ref == DEV else 45)
    assert merge.expression() == MERGE_BUDGET
    assert job.expression() == DEV_BUDGET
    assert step.expression() == STEP_BUDGET
    for bound in (merge, job, step):
        assert "inputs." not in str(bound.expression())
        assert "needs." not in str(bound.expression())
        assert "matrix." not in str(bound.expression())


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize(
    "value", [True, False, 0, -1, 121, 360, 1.5, 60.0, float("inf"), float("nan"), "60", "", [], {}]
)
def test_invalid_or_unbounded_budgets_are_refused(value: object) -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    with pytest.raises(ValueError):
        policy.parse_budget(value)
    with pytest.raises(ValueError):
        policy.Budget(cast(int, value))


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize("field", ["merge_group", "dev_push"])
@pytest.mark.parametrize("value", [True, 0, -1, 121, "120", 60.0, float("inf"), float("nan")])
def test_event_overrides_have_the_same_strict_bound(field: str, value: Any) -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    with pytest.raises(ValueError):
        policy.Budget(60, **{field: value})


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize(
    "expression",
    [
        "${{ inputs.timeout }}",
        "${{ matrix.timeout }}",
        "${{ needs.plan.outputs.timeout }}",
        "${{ github.event_name == 'push' && 360 || 60 }}",
        "${{ github.event_name == 'merge_group' && 0 || 60 }}",
        "${{ github.event_name == 'merge_group' && 42 || 120 }}",
    ],
)
def test_unknown_timeout_computations_are_refused(expression: str) -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    with pytest.raises(ValueError):
        policy.parse_budget(expression)


@pytest.mark.feature("protected-execution-budget-carrier")
def test_step_bounds_hold_for_each_job_event() -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    policy.validate_step_budget(policy.parse_budget(STEP_BUDGET), policy.parse_budget(DEV_BUDGET))
    policy.validate_step_budget(policy.Budget(1), policy.Budget(120))
    policy.validate_step_budget(policy.Budget(12), policy.Budget(22))
    with pytest.raises(ValueError, match="step"):
        policy.validate_step_budget(policy.Budget(2), policy.Budget(1))
    with pytest.raises(ValueError, match="step"):
        policy.validate_step_budget(policy.Budget(75), policy.parse_budget(DEV_BUDGET))
    with pytest.raises(ValueError, match="step"):
        policy.validate_step_budget(policy.parse_budget(STEP_BUDGET), policy.parse_budget(MERGE_BUDGET))


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize("pool", ["light", "standard", "batch", "queue"])
def test_all_four_pools_retain_merge_group_provenance(pool: str) -> None:
    from tests import test_ci_runner_trust as provenance

    case, answers = provenance.merge_group(["nestorcolt"])
    expected = {
        "light": "anton-oss-light",
        "standard": "anton-oss-queue",
        "batch": "anton-oss-batch",
        "queue": "anton-oss-queue",
    }
    assert provenance.decide(case, answers, pool) == (expected[pool], "admitted")
    assert provenance.decide(case, {}, pool)[0] == "ubuntu-latest"
    if pool == "queue":
        assert provenance.decide(provenance.source(), pool=pool)[0] == "ubuntu-latest"


@pytest.mark.feature("protected-execution-budget-carrier")
def test_candidate_recipe_budgets_do_not_add_internal_scheduling() -> None:
    api = importlib.import_module("scripts.ci_executor")
    policy = importlib.import_module("scripts.ci_executor.budgets")
    contract = api.candidate_contract()
    assert "concurrency" not in contract
    for name in api.RECIPE_NAMES:
        job = contract["jobs"]["execute" if name == "command" else "execute_" + name]
        assert "concurrency" not in job
        assert "strategy" not in job
        assert job["timeout-minutes"] == api.recipe(name).budget.expression()
    assert api.recipe("long").budget == policy.Budget(120)
    assert api.recipe("coverage").budget == policy.Budget(60, dev_push=90)
    assert api.recipe("queue_check").budget == policy.Budget(60, merge_group=42)
    assert ci_branch_lanes.protected_executor(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract}) == []


@pytest.mark.feature("protected-execution-budget-carrier")
def test_independent_protected_calls_need_no_shared_lane() -> None:
    from tests import test_ci_runner_trust as provenance

    workflow = provenance.caller()
    workflow["jobs"]["unit"]["strategy"] = {"fail-fast": False, "max-parallel": 2, "matrix": {"part": [1, 2]}}
    workflow["jobs"]["another"] = copy.deepcopy(workflow["jobs"]["unit"])
    before = copy.deepcopy(workflow)
    assert ci_branch_lanes.problems(workflow) == []
    assert workflow == before
    workflow["jobs"]["sibling"] = {"runs-on": "ubuntu-latest", "steps": [{"run": "true"}]}
    assert any("sibling" in problem for problem in ci_branch_lanes.problems(workflow))
    workflow["jobs"]["unit"]["with"]["timeout"] = 120
    assert any("unit" in problem for problem in ci_branch_lanes.problems(workflow))


@pytest.mark.feature("protected-execution-budget-carrier")
@pytest.mark.parametrize("plant", ["unbounded", "shared_concurrency"])
def test_budget_and_scheduling_plants_are_refused(plant: str) -> None:
    api = importlib.import_module("scripts.ci_executor")
    contract = api.candidate_contract()
    if plant == "unbounded":
        contract["jobs"]["execute_long"]["timeout-minutes"] = 0
    else:
        contract["concurrency"] = {"group": "every-caller", "cancel-in-progress": True}
    assert not api.is_candidate(contract)
    assert not ci_branch_lanes.protected_executor(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})


@pytest.mark.feature("protected-execution-budget-carrier")
def test_queue_allocation_stays_in_the_admitted_class() -> None:
    from scripts import ci_runner_classes
    from tests import test_ci_runner_trust as provenance

    api = importlib.import_module("scripts.ci_executor")
    contract = api.candidate_contract()
    table = {
        ci_runner_trust.EXECUTOR_FILE + "/" + name: ("hosted" if name == "admission" else "admitted")
        for name in contract["jobs"]
    }
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, provenance.POLICY) == []
    workflow = {"jobs": {"queue": {"runs-on": "anton-oss-queue"}}}
    assert ci_runner_classes.check({"caller.yml": workflow}, {"caller.yml/queue": "queue"}, provenance.POLICY)


@pytest.mark.feature("protected-execution-budget-carrier")
def test_both_event_alternatives_and_frozen_recipe_bounds_hold() -> None:
    from dataclasses import FrozenInstanceError

    policy = importlib.import_module("scripts.ci_executor.budgets")
    bound = policy.Budget(15, merge_group=42, dev_push=90)
    assert bound.resolve("merge_group", DEV) == 42
    assert bound.resolve("push", DEV) == 90
    assert bound.resolve("push", "refs/heads/main") == 15
    assert (
        bound.expression()
        == "${{ github.event_name == 'merge_group' && 42 || github.event_name == 'push' && github.ref == 'refs/heads/dev' && 90 || 15 }}"
    )
    with pytest.raises(FrozenInstanceError):
        bound.minutes = 360


@pytest.mark.feature("protected-execution-budget-carrier")
def test_every_public_workflow_timeout_has_a_bounded_representation() -> None:
    policy = importlib.import_module("scripts.ci_executor.budgets")

    observed: set[int | str] = set()
    public = []
    workflows = ROOT / ".github/workflows"
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow.get("jobs", {}).items():
            if "anton-oss" not in str(job.get("runs-on", "")):
                continue
            public.append((path.name, name))
            timeout = job.get("timeout-minutes")
            bound = policy.parse_budget(timeout)
            if timeout is not None:
                observed.add(timeout)
                assert bound.expression() == timeout
            for step in job.get("steps", []):
                if "timeout-minutes" in step:
                    timeout = step["timeout-minutes"]
                    observed.add(timeout)
                    limit = policy.parse_budget(timeout)
                    assert limit.expression() == timeout
                    policy.validate_step_budget(limit, bound)
    assert public
    assert {120, MERGE_BUDGET, DEV_BUDGET, STEP_BUDGET} <= observed
    expected = json.loads((ROOT / "tests/fixtures/ci_execution/budgets.json").read_text())
    for consumer in expected:
        workflow = yaml.safe_load((workflows / consumer["workflow"]).read_text())
        job = workflow["jobs"][consumer["job"]]
        budget = job["timeout-minutes"]
        if "step" in consumer:
            budget = next(step["timeout-minutes"] for step in job["steps"] if step.get("name") == consumer["step"])
        assert budget == consumer["budget"]
