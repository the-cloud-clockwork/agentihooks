import json
import os
import re
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_executor, ci_runner_trust
from scripts.ci_executor import authority, carriers
from scripts.ci_executor.__main__ import select
from tests.carried_jobs import context, exports, is_carried
from tests.test_ci_execution_authority import APP, SHAPE, call
from tests.test_ci_runner_trust import ACTORS, POLICY, TRUSTED, decide, merge_group, pull, queue_push, source

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = "./source/.github/actions/protected-job"
CONTEXT = json.dumps({"job": "test/unit", "minutes": 30, "matrix": {"shard": 1}})
OBJECT = "A carried job context is a JSON object"
NAMED = "A carried job context names its workflow and job"
BOUNDED = "A carried job runs from 1 to 120 minutes"
LABELS = frozenset({"anton-oss", "anton-oss-light", "anton-oss-batch", "anton-oss-queue"})


def secrets_of(name: str) -> dict[str, str]:
    return {secret: "${{ secrets." + secret + " }}" for secret in sorted(ci_executor.CARRIERS[name].secrets)}


def carrier_call(name: str, secrets: object, job: dict[str, Any] | None = None) -> list[str]:
    caller = {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "permissions": {"contents": "read"},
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
    checkout, verify, dispatched, restored = job["steps"]
    assert checkout == {
        "uses": "actions/checkout@v4",
        "with": {
            "sparse-checkout": ".github",
            "repository": "${{ needs.admission.outputs.repository }}",
            "ref": "${{ needs.admission.outputs.commit }}",
            "path": "source",
            "persist-credentials": False,
        },
    }
    assert restored == {"if": "always()", **checkout}
    assert verify["env"] == {"ADMITTED": "${{ needs.admission.outputs.commit }}"}
    assert dispatched == {
        "id": "command",
        "uses": DISPATCH,
        "with": {"context": "${{ inputs.command }}"} | secrets_of(name),
    }
    assert job["runs-on"] == ci_runner_trust.ADMITTED_RUNNER
    assert held.profile == authority.CALLER
    assert "permissions" not in job and "permissions" not in contract
    assert job["timeout-minutes"] == "${{ fromJSON(needs.admission.outputs.minutes) }}"
    assert authority.authority_of(job, None) == held
    chosen = "${{ needs.admission.outputs.recipe == '" + name + "' }}"
    if name != "job":
        assert job["if"] == (authority.guard(chosen) if held.secrets else chosen)
    assert set(job.get("services", {})) == set(carriers.SERVED.get(name, ()))
    assert set(job["outputs"]) == set(ci_executor.OUTPUTS)


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_installed_executor_carries_every_carrier() -> None:
    installed = yaml.safe_load((ROOT / ".github/workflows" / ci_runner_trust.EXECUTOR_FILE).read_text())
    assert ci_executor.is_candidate(installed)
    planted = deepcopy(installed)
    planted["jobs"]["execute"]["runs-on"] = "anton-oss"
    assert not ci_executor.is_candidate(planted)
    assert not ci_executor.is_candidate({**installed, "defaults": object()})
    assert installed["jobs"].keys() == ci_executor.candidate_contract()["jobs"].keys()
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
def test_a_carried_job_runs_with_its_callers_own_protected_profile() -> None:
    refused = [
        "tests.yml/unit: protected execution hands a carried job its caller's grant, which must be a protected profile"
    ]
    unread = ["tests.yml/unit: protected execution needs the caller to grant contents read"]
    for profile in authority.PROFILES.values():
        assert call("job", APP, profile) == ([] if "contents" in profile else unread)
    assert call("job", APP, "write-all") == refused
    assert call("job", APP, {"contents": "write", "packages": "write"}) == refused
    assert call("command", APP, "write-all") == []
    assert call("job", APP) == refused


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_executor_requests_no_more_than_read_so_any_caller_can_start_it() -> None:
    contract = ci_executor.candidate_contract()
    explicit = {name: job["permissions"] for name, job in contract["jobs"].items() if "permissions" in job}
    assert set(contract["jobs"]) - set(explicit) == {"execute_" + name for name in ci_executor.CARRIERS}
    assert set(map(json.dumps, explicit.values())) == {'{"contents": "read"}'}


@pytest.mark.feature("protected-execution-job-carrier")
def test_an_undeclared_token_grant_is_red() -> None:
    contract = ci_executor.candidate_contract()
    del contract["jobs"]["admission"]["permissions"]
    assert "admission: its permissions are not a protected profile" in authority.contract_problems(contract)
    planted = ci_executor.candidate_contract()
    held = {"execute": authority.Authority()}
    planted["jobs"]["execute"]["permissions"] = {"contents": "write"}
    with pytest.raises(ValueError, match="execute: its steps hold other secrets than its recipe declares"):
        authority.authorized(planted, {"execute": authority.Authority(authority.CALLER)})
    assert authority.authorized(planted, held)["jobs"]["execute"]["permissions"] == {"contents": "read"}


@pytest.mark.feature("protected-execution-job-carrier")
def test_a_job_without_its_own_grant_holds_the_workflows() -> None:
    assert authority.authority_of({"steps": []}, None) == authority.Authority(authority.CALLER)
    assert authority.authority_of({"steps": []}, {"contents": "write"}) == authority.Authority("write-contents")
    inheriting = deepcopy(ci_runner_trust.executor_contract())
    inheriting["jobs"]["execute"]["if"] = "${{ needs.admission.outputs.recipe == 'job' }}"
    with pytest.raises(ValueError, match="^execute: its steps hold other secrets than its recipe declares$"):
        authority.authorized(inheriting, {"execute": authority.Authority(authority.CALLER)})


@pytest.mark.feature("protected-execution-job-carrier")
def test_admission_bounds_the_callers_minutes() -> None:
    assert select("job", {"COMMAND": CONTEXT}) == "recipe=job\nbase=\nminutes=30\n"
    assert select("job_sonar", {"COMMAND": json.dumps({"job": "test/sonar", "minutes": 120})}).endswith("minutes=120\n")
    assert select("command", {"COMMAND": "not json"}) == "recipe=command\nbase=\n"
    assert select("job", {"COMMAND": json.dumps({"job": "test/unit", "minutes": 1})}).endswith("minutes=1\n")
    with pytest.raises(KeyError):
        select("job", {})


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("", OBJECT),
        ("make test", OBJECT),
        ("[]", OBJECT),
        (json.dumps({"minutes": 10}), NAMED),
        (json.dumps({"job": "unit", "minutes": 10}), NAMED),
        (json.dumps({"job": "../etc/passwd", "minutes": 10}), NAMED),
        (json.dumps({"job": "test/unit"}), BOUNDED),
        (json.dumps({"job": "test/unit", "minutes": 0}), BOUNDED),
        (json.dumps({"job": "test/unit", "minutes": 121}), BOUNDED),
        (json.dumps({"job": "test/unit", "minutes": "10"}), BOUNDED),
        (json.dumps({"job": "test/unit", "minutes": True}), BOUNDED),
        (json.dumps({"job": "test/unit", "minutes": 1.5}), BOUNDED),
    ],
)
def test_admission_refuses_a_context_without_a_job_or_a_bounded_budget(command: str, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        select("job", {"COMMAND": command})


@pytest.mark.feature("protected-execution-job-carrier")
def test_a_caller_bounded_budget_takes_no_event_alternative() -> None:
    from scripts.ci_executor.budgets import Budget

    message = "A caller bounded budget takes its minutes from the admitted context alone"
    with pytest.raises(ValueError, match=f"^{message}$"):
        Budget(120, merge_group=42, caller=True)
    with pytest.raises(ValueError, match=f"^{message}$"):
        Budget(120, dev_push=90, caller=True)
    assert Budget(120, caller=True).resolve("pull_request", "") == 120
    for name in ci_executor.CARRIERS:
        assert ci_executor.recipe(name).budget == Budget(120, caller=True)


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
def test_the_carrier_proof_waits_for_the_artifact_it_just_uploaded() -> None:
    steps = carriers.discover(ROOT)["protected-execution-proof/carrier"]["runs"]["steps"]
    uses = [step.get("uses") for step in steps]
    sent = uses.index("actions/upload-artifact@v4")
    assert uses[sent + 1] == "./.github/actions/await-download"
    assert steps[sent + 1]["with"]["name"] == steps[sent]["with"]["name"]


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
    assert document["runs"]["steps"][0] == {
        "name": "Refuse a job no composite carries",
        "if": '${{ !contains(fromJSON(\'["test/lint","test/sonar"]\'), fromJSON(inputs.context).job) }}',
        "shell": "bash",
        "env": {"JOB": "${{ fromJSON(inputs.context).job }}"},
        "run": 'echo "::error::No protected job composite carries $JOB"\nexit 1',
    }
    every = {"inputs": {"context": {}, **{secret: {} for secret in authority.SECRETS}}}
    held = carriers.dispatcher({"test/all": every}, ci_executor.OUTPUTS)["runs"]["steps"][1]["with"]
    assert set(held) == {"context", *authority.SECRETS}


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize(
    ("jobs", "message"),
    [
        (
            {"test/unit": {"inputs": {"context": {}, "MY_TOKEN": {}}}},
            "test/unit: a job composite takes its context and named secrets only",
        ),
        (
            {"test/unit": {"outputs": {"undeclared": {}}}},
            "test/unit: output undeclared is not one the protected executor returns",
        ),
        ({"test/a-b": {}, "test/a_b": {}}, "Carried jobs need distinct workflow and job names"),
        ({"Test/Unit": {}}, "Carried jobs need distinct workflow and job names"),
    ],
)
def test_the_dispatcher_refuses_undeclared_secrets_outputs_and_names(jobs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        carriers.dispatcher(jobs, ci_executor.OUTPUTS)


@pytest.mark.feature("protected-execution-job-carrier")
def test_the_dispatcher_command_writes_checks_and_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = tmp_path / ".github/jobs/test/unit/action.yml"
    job.parent.mkdir(parents=True)
    job.write_text(yaml.safe_dump({"inputs": {"context": {}, "SONAR_TOKEN": {}}, "outputs": {"analysis": {}}}))
    monkeypatch.chdir(tmp_path)
    assert carriers.main(["--write"]) == 0
    assert carriers.main(["--write"]) == 0
    written = (tmp_path / carriers.DISPATCHER).read_text()
    assert written == carriers.text(tmp_path)
    assert yaml.safe_load(written)["runs"]["steps"][1]["with"]["SONAR_TOKEN"] == "${{ inputs.SONAR_TOKEN }}"
    (tmp_path / carriers.DISPATCHER).unlink()
    monkeypatch.setattr("sys.argv", ["carriers", "--write"])
    assert carriers.main() == 0
    assert (tmp_path / carriers.DISPATCHER).read_text() == written
    capsys.readouterr()
    assert carriers.main([]) == 0
    assert capsys.readouterr().out == "The dispatcher carries every job composite\n"
    (tmp_path / carriers.DISPATCHER).write_text(written + "\n")
    assert carriers.main([]) == 1
    assert capsys.readouterr().out == f"{carriers.DISPATCHER} is stale; run --write\n"
    assert (tmp_path / carriers.DISPATCHER).read_text() == written + "\n"
    with pytest.raises(
        ValueError, match="^Run with --write to regenerate the dispatcher, or with no arguments to check it$"
    ):
        carriers.main(["--check"])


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
def test_a_hosted_admission_runs_a_secret_carriers_job_without_its_secrets() -> None:
    jobs = ci_executor.candidate_contract()["jobs"]
    secretive = [name for name, held in ci_executor.CARRIERS.items() if held.secrets]
    assert secretive == ["job_apps", "job_agenticore", "job_sonar", "job_docs"]
    for name in secretive:
        assert jobs["execute_" + name]["if"].endswith(" && " + authority.TRUSTED + " }}")
    assert jobs["execute_job"]["if"] == (
        "${{ needs.admission.outputs.recipe == 'job' || contains(fromJSON('"
        + '["job_apps","job_agenticore","job_sonar","job_docs"]'
        + "'), needs.admission.outputs.recipe) && !"
        + authority.TRUSTED
        + " }}"
    )
    assert jobs["execute_job"]["steps"][2]["with"] == {"context": "${{ inputs.command }}"}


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


@pytest.mark.feature("protected-execution-job-carrier")
def test_every_carried_call_names_a_composite_its_context_and_secrets_feed() -> None:
    composites = carriers.discover(ROOT)
    calls = {
        (path.stem, name): job
        for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
        for name, job in yaml.safe_load(path.read_text())["jobs"].items()
        if is_carried(job)
    }
    for (workflow, name), job in calls.items():
        given = context(job)
        shared = {"proofs/focused-tests", "swarm-image/publish", "swarm-node-image/image"}
        shared |= {"hive-worker/kind", "hive-worker/contracts"}
        borrowed = workflow in ("dev-push", "dev-short") and given["job"] in shared
        home = "dev-push" if workflow == "dev-short" else workflow
        assert borrowed or given["job"].split("/")[0] == home, name
        assert carriers.minutes(json.dumps(given)) == given["minutes"], (workflow, name)
        action = composites[given["job"]]
        held = ci_executor.CARRIERS[job["with"]["recipe"]].secrets
        assert set(action["inputs"]) - {"context"} <= held, (workflow, name)
        read = set(re.findall(r"fromJSON\(inputs\.context\)\.([a-z]+)", json.dumps(action)))
        assert read <= set(given), (workflow, name)
    called = {context(job)["job"] for job in calls.values()}
    assert called == set(composites) - {"protected-execution-proof/carrier"}


CALLS = {
    f"{path.name}/{name}": job
    for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
    for name, job in yaml.safe_load(path.read_text())["jobs"].items()
    if job.get("uses") == ci_runner_trust.EXECUTOR_CALL
}
EXPORTING = {
    name: action["runs"]["steps"][0]
    for name, action in carriers.discover(ROOT).items()
    if exports(action["runs"]["steps"])
}


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize("name", sorted(CALLS))
def test_every_job_behind_the_executor_reaches_a_home_lab_runner_only_for_a_trusted_run(name: str) -> None:
    pool = CALLS[name]["with"]["pool"]
    push = {"ref": "refs/heads/dev", "payload": {}}
    outsiders = [
        source(payload={"pull_request": pull(7, "nestorcolt", head="Outsider-1/agentihooks")}),
        source(payload={"pull_request": pull(9, "Outsider-1")}),
        *(
            source(event, actor=actor, triggering_actor=again, **push)
            for event in sorted(ci_runner_trust.ACTOR_EVENTS)
            for actor, again in (("Outsider-1", "Outsider-1"), ("nestorcolt", "Outsider-1"))
        ),
    ]
    hosted = {"ubuntu-latest"}
    assert {decide(case, pool=pool)[0] for case in [*outsiders, source("pull_request_target")]} == hosted
    queued = [merge_group(["Outsider-1"]), queue_push(["Outsider-1"])]
    assert {decide(case, answers, pool)[0] for case, answers in queued} == hosted
    label = ci_runner_trust.CLASS_POOLS[pool]
    trusted = [source(event, **push) for event in sorted(ci_runner_trust.ACTOR_EVENTS)]
    assert {decide(case, pool=pool)[0] for case in trusted} == {label}
    assert decide(*queue_push(["nestorcolt"]), pool)[0] == label
    assert decide(*merge_group(["nestorcolt"]), pool)[0] == ci_runner_trust.QUEUE_POOLS.get(label, label)


@pytest.mark.feature("protected-execution-job-carrier")
@pytest.mark.parametrize("name", sorted(EXPORTING))
def test_a_carried_job_exports_every_variable_of_its_job_environment_unchanged(name: str, tmp_path: Path) -> None:
    step = EXPORTING[name]
    values = {variable: f"{variable} value\nEOF" for variable in step["env"]}
    exported = tmp_path / "env"
    environ = {**os.environ, **values, "GITHUB_ENV": str(exported)}
    subprocess.run(["bash", "-e", "-c", step["run"]], env=environ, check=True)
    lines = exported.read_text()
    found = dict(re.findall(r"^(\w+)<<(?:\S+)\n(.*?)\n[0-9a-f-]{36}$", lines, re.MULTILINE | re.DOTALL))
    assert found == values
