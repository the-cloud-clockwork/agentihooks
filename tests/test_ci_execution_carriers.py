import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_executor, ci_runner_trust
from scripts.ci_executor import authority, carriers
from scripts.ci_executor.__main__ import select
from tests.test_ci_execution_authority import APP, SHAPE, call
from tests.test_ci_runner_trust import ACTORS, POLICY, TRUSTED, decide, pull, source

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = "./source/.github/actions/protected-job"
CONTEXT = json.dumps({"job": "test/unit", "minutes": 30, "matrix": {"shard": 1}})
LABELS = frozenset({"anton-oss", "anton-oss-light", "anton-oss-batch", "anton-oss-queue"})


def secrets_of(name: str) -> dict[str, str]:
    return {secret: "${{ secrets." + secret + " }}" for secret in sorted(ci_executor.CARRIERS[name].secrets)}


def carrier_call(name: str, secrets: object, job: dict[str, Any] | None = None) -> list[str]:
    caller = {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "permissions": ci_executor.CARRIERS[name].permissions,
        "with": {"pool": "standard", "recipe": name, "command": CONTEXT},
        "secrets": secrets,
    } | (job or {})
    workflows = {
        ci_runner_trust.EXECUTOR_FILE: ci_executor.candidate_contract(),
        "tests.yml": {"on": {"pull_request": {}}, "jobs": {"unit": caller}},
    }
    return ci_runner_trust.check(workflows, POLICY)


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize("name", sorted(ci_executor.CARRIERS))
def test_every_carrier_runs_only_the_dispatcher_from_the_admitted_commit(name: str) -> None:
    contract = ci_executor.candidate_contract()
    job = contract["jobs"]["execute_" + name]
    held = ci_executor.CARRIERS[name]
    checkout, verify, dispatched = job["steps"]
    assert checkout["with"]["ref"] == "${{ needs.admission.outputs.commit }}"
    assert checkout["with"]["path"] == "source"
    assert verify["env"] == {"ADMITTED": "${{ needs.admission.outputs.commit }}"}
    assert dispatched == {
        "id": "command",
        "uses": DISPATCH,
        "with": {"context": "${{ inputs.command }}"} | secrets_of(name),
    }
    assert job["runs-on"] == ci_runner_trust.ADMITTED_RUNNER
    assert job["permissions"] == held.permissions
    assert job["timeout-minutes"] == "${{ fromJSON(needs.admission.outputs.minutes) }}"
    assert authority.authority_of(job, contract["permissions"]) == held
    assert (authority.TRUSTED in job["if"]) is held.privileged
    assert set(job.get("services", {})) == set(carriers.SERVED.get(name, ()))
    assert set(job["outputs"]) == set(ci_executor.OUTPUTS)


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_installed_executor_carries_every_carrier() -> None:
    installed = yaml.safe_load((ROOT / ".github/workflows" / ci_runner_trust.EXECUTOR_FILE).read_text())
    assert ci_executor.is_candidate(installed)
    planted = deepcopy(installed)
    planted["jobs"]["execute"]["runs-on"] = "anton-oss"
    assert not ci_executor.is_candidate(planted)
    if "execute_job" in installed["jobs"]:
        assert {"execute_" + name for name in ci_executor.CARRIERS} <= set(installed["jobs"])
        assert installed["jobs"]["admission"]["outputs"]["minutes"] == "${{ steps.select.outputs.minutes }}"
        assert installed["jobs"]["admission"]["steps"][1]["env"]["COMMAND"] == "${{ inputs.command }}"


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize("name", sorted(ci_executor.CARRIERS))
def test_a_carrier_call_passes_exactly_its_named_secrets(name: str) -> None:
    named = APP | secrets_of(name)
    assert carrier_call(name, named) == []
    assert carrier_call(name, "inherit") == [SHAPE]
    assert carrier_call(name, {**named, "SONAR_TOKEN": "${{ secrets.OTHER_TOKEN }}"}) == [SHAPE]
    extra = next(secret for secret in sorted(authority.SECRETS) if secret not in named)
    assert carrier_call(name, {**named, extra: "${{ secrets." + extra + " }}"}) == [SHAPE]
    if ci_executor.CARRIERS[name].secrets - set(APP):
        assert carrier_call(name, APP) == [SHAPE]


@pytest.mark.feature("protected-execution-job-carrier")
def test_a_carrier_caller_grants_at_least_its_profile() -> None:
    assert call("job_packages", APP, {"contents": "read"}) == [
        "tests.yml/unit: protected execution needs the caller to grant contents read, packages write"
    ]
    assert call("job_packages", APP, {"contents": "read", "packages": "write"}) == []


@pytest.mark.feature("protected-execution-job-carrier")
def test_admission_bounds_the_callers_minutes() -> None:
    assert select("job", {"COMMAND": CONTEXT}) == "recipe=job\nbase=\nminutes=30\n"
    assert select("job_sonar", {"COMMAND": json.dumps({"job": "test/sonar", "minutes": 120})}).endswith("minutes=120\n")
    assert select("command", {"COMMAND": "not json"}) == "recipe=command\nbase=\n"


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    "command",
    [
        "",
        "make test",
        "[]",
        json.dumps({"minutes": 10}),
        json.dumps({"job": "unit", "minutes": 10}),
        json.dumps({"job": "../etc/passwd", "minutes": 10}),
        json.dumps({"job": "test/unit"}),
        json.dumps({"job": "test/unit", "minutes": 0}),
        json.dumps({"job": "test/unit", "minutes": 121}),
        json.dumps({"job": "test/unit", "minutes": "10"}),
        json.dumps({"job": "test/unit", "minutes": True}),
        json.dumps({"job": "test/unit", "minutes": 1.5}),
    ],
)
def test_admission_refuses_a_context_without_a_job_or_a_bounded_budget(command: str) -> None:
    with pytest.raises(ValueError):
        select("job", {"COMMAND": command})


@pytest.mark.feature("protected-execution-job-carrier")
def test_a_caller_bounded_budget_takes_no_event_alternative() -> None:
    from scripts.ci_executor.budgets import Budget

    with pytest.raises(ValueError):
        Budget(120, merge_group=42, caller=True)
    assert Budget(120, caller=True).resolve("pull_request", "") == 120


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_committed_dispatcher_carries_every_job_composite() -> None:
    assert (ROOT / carriers.DISPATCHER).read_text() == carriers.text(ROOT)
    document = yaml.safe_load((ROOT / carriers.DISPATCHER).read_text())
    jobs = carriers.discover(ROOT)
    steps = document["runs"]["steps"]
    assert "protected-execution-proof/carrier" in jobs
    assert steps[0]["run"].endswith("exit 1")
    assert json.dumps(sorted(jobs), separators=(",", ":")) in steps[0]["if"]
    assert [step["uses"] for step in steps[1:]] == [f"./source/.github/jobs/{job}" for job in sorted(jobs)]
    assert set(document["inputs"]) == {"context", *authority.SECRETS}


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_dispatcher_passes_a_job_only_the_secrets_it_declares() -> None:
    jobs = {
        "test/sonar": {"inputs": {"context": {}, "SONAR_TOKEN": {}}, "outputs": {"analysis": {}}},
        "test/lint": {"inputs": {"context": {}}, "outputs": {"analysis": {}, "lab_lint": {}}},
    }
    document = carriers.dispatcher(jobs, ci_executor.OUTPUTS)
    lint, sonar = document["runs"]["steps"][1:]
    assert lint["with"] == {"context": "${{ inputs.context }}"}
    assert sonar["with"] == {"context": "${{ inputs.context }}", "SONAR_TOKEN": "${{ inputs.SONAR_TOKEN }}"}
    assert document["outputs"]["analysis"] == {
        "value": "${{ steps.job_test_lint.outputs.analysis || steps.job_test_sonar.outputs.analysis }}"
    }


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    "jobs",
    [
        {"test/unit": {"inputs": {"context": {}, "MY_TOKEN": {}}}},
        {"test/unit": {"outputs": {"undeclared": {}}}},
        {"test/a-b": {}, "test/a_b": {}},
        {"Test/Unit": {}},
    ],
)
def test_the_dispatcher_refuses_undeclared_secrets_outputs_and_names(jobs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        carriers.dispatcher(jobs, ci_executor.OUTPUTS)


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    "case",
    [
        source(payload={"pull_request": pull(7, "nestorcolt", head="Outsider-1/agentihooks")}),
        source(actor="Outsider-1", triggering_actor="Outsider-1", payload={"pull_request": pull(9, "Outsider-1")}),
        source(payload={"pull_request": pull(9, "Outsider-1")}),
        source(triggering_actor="Outsider-1"),
        source(
            workflow_ref="the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@refs/pull/9/merge"
        ),
        source(workflow_ref="Outsider-1/agentihooks/.github/workflows/protected-execution.yml@refs/heads/main"),
    ],
    ids=["fork", "outsider", "outsider-author", "outsider-rerun", "modified-workflow", "forked-workflow"],
)
@pytest.mark.parametrize("pool", ["light", "standard", "batch"])
def test_a_fork_outsider_or_modified_workflow_never_gets_a_home_lab_label(
    case: ci_runner_trust.Source, pool: str
) -> None:
    runner, _ = decide(case, pool=pool)
    assert runner == "ubuntu-latest"
    assert runner not in LABELS


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    ("pool", "label"), [("light", "anton-oss-light"), ("standard", "anton-oss"), ("batch", "anton-oss-batch")]
)
def test_an_organization_member_gets_the_home_lab_label(pool: str, label: str) -> None:
    assert decide(source(), TRUSTED, pool) == (label, "admitted")


@pytest.mark.feature("protected-execution-job-carrier")
def test_a_hosted_admission_skips_every_privileged_carrier() -> None:
    contract = ci_executor.candidate_contract()
    for name, held in ci_executor.CARRIERS.items():
        condition = contract["jobs"]["execute_" + name]["if"]
        if held.privileged:
            assert condition == authority.guard("${{ needs.admission.outputs.recipe == '" + name + "' }}")
            assert "'ubuntu-latest'" not in condition


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    "plant",
    ["local", "ref", "fork", "step", "action", "runner"],
)
def test_a_modified_executor_or_caller_is_red(plant: str) -> None:
    contract = deepcopy(ci_executor.candidate_contract())
    uses = ci_runner_trust.EXECUTOR_CALL
    if plant == "local":
        uses = "./.github/workflows/protected-execution.yml"
    elif plant == "ref":
        uses = uses.replace("@main", "@dev")
    elif plant == "fork":
        uses = uses.replace("the-cloud-clockwork", "Outsider-1")
    elif plant == "step":
        contract["jobs"]["execute_job"]["steps"][2]["uses"] = "./source/.github/jobs/test/unit"
    elif plant == "action":
        contract["jobs"]["execute_job"]["steps"][2]["with"]["context"] = "${{ github.event.pull_request.title }}"
    else:
        contract["jobs"]["execute_job"]["runs-on"] = "anton-oss"
    caller = {
        "uses": uses,
        "with": {"pool": "light", "recipe": "job", "command": CONTEXT},
        "secrets": APP,
    }
    workflows = {
        ci_runner_trust.EXECUTOR_FILE: contract,
        "tests.yml": {"on": {"pull_request": {}}, "jobs": {"unit": caller}},
    }
    assert ci_executor.is_candidate(contract) is (plant in ("local", "ref", "fork"))
    assert ci_runner_trust.check(workflows, POLICY)


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize("label", sorted(LABELS))
def test_a_job_naming_a_home_lab_label_directly_is_red(label: str) -> None:
    planted = {"on": {"pull_request": {}}, "jobs": {"unit": {"runs-on": label, "steps": [{"run": "true"}]}}}
    assert ci_runner_trust.check({"tests.yml": planted}, ACTORS) == [
        "tests.yml/unit: runner trust requires protected actors, triggering actor, same repository and no target event"
    ]


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_executor_reaches_at_most_four_home_lab_labels() -> None:
    reachable = {*ci_runner_trust.CLASS_POOLS.values(), *ci_runner_trust.QUEUE_POOLS.values()}
    assert reachable == LABELS
    assert set(authority.ADMITTED_POOLS) == LABELS
    assert len(authority.ADMITTED_POOLS) <= 4
