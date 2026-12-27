import hashlib
import json
from datetime import date
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes, ci_runner_trust
from scripts.ci_executor import candidate_contract, is_candidate, recipe, render_steps
from scripts.ci_executor.__main__ import select

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
STATE_KEYS = ("id", "if", "continue-on-error", "timeout-minutes")
COMMAND = 'bash --noprofile --norc -eo pipefail -c "$COMMAND"'
PROVEN = ["state", "failed", "matrix", "skipped", "carrier", "stray", "overdue", "services", "transfers", "credentials"]
CANDIDATE = "977aea44213845c4b1ccf48d9c4e635c2c9c7175aebaba0c4fec1ffb9fd8e0c0"
RENDERED = {
    "command": "6171bc3b7aa9876d6abbd51ee06af7642d4af3c391fd6e91caf14ddab864e56f",
    "toolchain": "8630d9b65bff0c2fb9554ef46e30cf2bb87ac3652e8a16a249e59cb59a43114c",
    "comparison": "e46acbee06d184fad4142a582cf216094b3638ea468c3a4c62244ed218166512",
    "composites": "4bf94370c139461379e41cd3bf73994b4432b9a4f1f0240a5b133b752c6f512c",
}
PRODUCERS = {
    "mutation-replay.yml/plan": ("shards",),
    "proofs.yml/tests-plan": ("authoritative", "matrix", "paths"),
    "test.yml/reuse": ("reused", "run", "attempt", "grader"),
    "test.yml/kind-due": ("due",),
    "test.yml/lab-authority": ("authoritative",),
    "test.yml/lab-verdict": (
        "authoritative",
        "lab_lint",
        "lab_type-gate",
        "lab_docs",
        "lab_semgrep",
        "lab_writer-lock",
        "lab_test-count",
        "lab_unit-selected",
        "lab_unit",
        "lab_shard-check",
        "lab_sonar",
        "lab_mutation",
    ),
    "test.yml/select": ("key", "queued", "base", "source", "scope", "legs", "count", "sonar"),
    "test.yml/split": ("source", "reused", "branch", "run", "commit", "queue_312", "queue_legs", "requeue", "restored"),
    "test.yml/unit": ("reused",),
    "test.yml/unit-lost": ("matrix",),
    "test.yml/sonar": ("analysis",),
    "test.yml/sonar-after-unit": ("analysis",),
    "test.yml/queue-fail-fast": ("failed",),
    "proofs.yml/mutation-plan": (
        "shards",
        "stats_parts",
        "bases",
        "browser",
        "forwarded",
        "selection",
        "durations",
        "collected",
        "probe",
        "probe_shards",
    ),
    "proofs.yml/mutation-refine": ("shards", "probe", "probe_shards"),
    "proofs.yml/mutation-replan": ("shards",),
    "writer-lock.yml/inputs": ("hit", "key", "hive_join", "tick", "events", "features", "lab_sandbox"),
}


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stateless(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in step.items() if key != "id"} for step in steps]


def _current(contract: dict[str, Any]) -> dict[str, Any]:
    contract["on"]["workflow_call"].pop("outputs", None)
    contract["jobs"]["admission"]["outputs"].pop("authoritative", None)
    kept = {"admission", "execute", "execute_toolchain", "execute_comparison", "execute_composites"}
    for name in [name for name in contract["jobs"] if name not in kept]:
        del contract["jobs"][name]
    for name, job in contract["jobs"].items():
        if name != "admission":
            job.pop("outputs", None)
            job["steps"] = _stateless(job["steps"])
    return contract


def _api() -> Any:
    return import_module("scripts.ci_executor")


def _recipe(*steps: Any, env: dict[str, str] | None = None, outputs: dict[str, Any] | None = None) -> Any:
    return _api().Recipe("reviewed", steps, env or {}, outputs or {})


def _run(name: str, condition: str = "", **state: Any) -> Any:
    api = _api()
    return api.RunStep("true", state=api.StepState(name, condition, **state))


def _graded(caller: dict[str, Any]) -> list[str]:
    return ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: candidate_contract(), "caller.yml": caller})


def _caller(read: str, **caller: Any) -> dict[str, Any]:
    call = {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "with": {"pool": "light", "command": "make plan"},
        "secrets": {name: "${{ secrets." + name + " }}" for name in ci_runner_trust.EXECUTOR_SECRETS},
    }
    return {
        "jobs": {
            "select": call | caller,
            "consume": {
                "needs": ["select"],
                "runs-on": "ubuntu-latest",
                "steps": [{"run": 'echo "$VALUE"', "env": {"VALUE": read}}],
            },
        }
    }


def _declared(contract: dict[str, Any]) -> list[str]:
    return [name for name in contract["jobs"] if name != "admission"]


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize("name", sorted(RENDERED))
def test_catalogue_recipes_render_their_current_steps_apart_from_declared_state(name: str) -> None:
    assert _digest(_stateless(render_steps(recipe(name)))) == RENDERED[name]


@pytest.mark.feature("protected-execution-step-state")
def test_candidate_changes_only_by_declared_state_outputs_and_the_state_recipe() -> None:
    contract = _current(candidate_contract())
    assert contract["jobs"]["admission"]["runs-on"] == ci_runner_trust.home("light")
    contract["jobs"]["admission"]["runs-on"] = "ubuntu-latest"
    assert _digest(contract) == CANDIDATE


@pytest.mark.feature("protected-execution-step-state")
def test_every_command_step_keeps_its_failure_semantics() -> None:
    contract = candidate_contract()
    for name in [name for name in _declared(contract) if name.removeprefix("execute_") not in _api().CARRIERS]:
        job = contract["jobs"][name]
        commands = [step for step in job["steps"] if step.get("run") == COMMAND]
        assert len(commands) == 1, name
        secrets = sorted(recipe("command" if name == "execute" else name.removeprefix("execute_")).authority.secrets)
        expected = {"COMMAND": "${{ inputs.command }}"} | {
            secret: "${{ secrets." + secret + " }}" for secret in secrets
        }
        assert commands[0]["env"] == expected, name
        assert not {"if", "continue-on-error", "timeout-minutes"} & set(commands[0]), name
        assert "continue-on-error" not in job, name


@pytest.mark.feature("protected-execution-step-state")
def test_the_installed_contract_declares_no_outputs_or_step_state() -> None:
    contract = ci_runner_trust.executor_contract()
    assert "outputs" not in contract["on"]["workflow_call"]
    assert "outputs" not in contract["jobs"]["execute"]
    assert all(not set(STATE_KEYS) & set(step) for step in contract["jobs"]["execute"]["steps"])


@pytest.mark.feature("protected-execution-step-state")
def test_step_state_renders_native_keys_only_when_declared() -> None:
    api = _api()
    steps = render_steps(
        _recipe(
            api.RunStep("make build", state=api.StepState("build", timeout_minutes=60)),
            api.ActionStep(
                "actions/setup-python@v5",
                {"python-version": "3.12"},
                state=api.StepState("python", "steps.build.outcome == 'success'", True, 1),
            ),
            api.RunStep("make clean", state=api.StepState("clean", "always()")),
            api.RunStep("true", state=api.StepState(timeout_minutes=0)),
        )
    )
    assert steps[2] == {
        "id": "build",
        "timeout-minutes": 60,
        "run": "make build",
        "env": {},
        "shell": "bash",
        "working-directory": "source",
    }
    assert steps[3] == {
        "id": "python",
        "if": "${{ steps.build.outcome == 'success' }}",
        "continue-on-error": True,
        "timeout-minutes": 1,
        "uses": "actions/setup-python@v5",
        "with": {"python-version": "3.12"},
    }
    assert steps[4] == {
        "id": "clean",
        "if": "${{ always() }}",
        "run": "make clean",
        "env": {},
        "shell": "bash",
        "working-directory": "source",
    }
    assert steps[5] == {"run": "true", "env": {}, "shell": "bash", "working-directory": "source"}


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "condition",
    [
        "success()",
        "failure()",
        "always()",
        "cancelled()",
        "!cancelled()",
        "steps.first.outcome == 'failure' && steps.first.conclusion == 'success'",
        "failure() || (steps.first.outputs.hit != 'true' && !steps.first.outputs.lab_type-gate)",
        "steps.first.outputs.hit",
        "steps.first.outputs.x==''",
        "  always()  ",
        "!(steps.first.outcome == 'cancelled')",
        "!steps.first.outcome == 'failure'",
    ],
)
def test_conditions_read_status_functions_and_earlier_step_results(condition: str) -> None:
    steps = render_steps(_recipe(_run("first"), _run("second", condition)))
    assert steps[-1]["if"] == "${{ " + condition + " }}"


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "condition",
    [
        "inputs.command == 'x'",
        "github.event.pull_request.title == 'x'",
        "env.TOKEN == 'x'",
        "secrets.TOKEN",
        "contains(steps.first.outputs.hit, 'x')",
        "format('{0}', steps.first.outcome)",
        "steps.later.outcome == 'success'",
        "steps.second.outcome == 'success'",
        "steps.missing.outcome == 'success'",
        "steps.first.outputs == 'x'",
        "steps.first.result == 'x'",
        "steps.first.outputs.hit.more",
        "steps.first.outcome = 'failure'",
        "(steps.first.outcome == 'failure'",
        "steps.first.outcome == 'failure')",
        "(steps.first.outcome == 'failure' 'x')",
        "steps.first.outcome == '}}'",
        "steps.first.outcome == '{x}'",
        "${{ always() }}",
        "always() &&",
        "&& always()",
        "steps.first.outcome == 'a' == 'b'",
        "'a' 'b'",
        "'it''s'",
        "success",
        "noop()",
        "steps.first.outcome == !'x'",
        "always() # trailing",
        "   ",
    ],
)
def test_conditions_outside_the_closed_grammar_are_refused(condition: str) -> None:
    with pytest.raises(ValueError):
        render_steps(_recipe(_run("first"), _run("second", condition), _run("later")))


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "state",
    [
        {"id": "9lives"},
        {"id": "-dash"},
        {"id": "has space"},
        {"id": "first"},
        {"id": 5},
        {"condition": 5},
        {"continue_on_error": "yes"},
        {"continue_on_error": 1},
        {"timeout_minutes": 61},
        {"timeout_minutes": -1},
        {"timeout_minutes": True},
        {"timeout_minutes": "5"},
        {"timeout_minutes": 1.5},
    ],
)
def test_step_state_refuses_malformed_ids_flags_and_unbounded_timeouts(state: dict[str, Any]) -> None:
    api = _api()
    with pytest.raises(ValueError):
        render_steps(_recipe(_run("first"), api.RunStep("true", state=api.StepState(**state))))


@pytest.mark.feature("protected-execution-step-state")
def test_step_state_accepts_well_formed_ids_and_the_job_deadline() -> None:
    api = _api()
    steps = render_steps(
        _recipe(
            api.RunStep("true", state=api.StepState("_under")),
            api.RunStep("true", state=api.StepState("with-dash_9", timeout_minutes=api.STEP_MINUTES)),
            api.ActionStep("actions/setup-python@v5", state=api.StepState("Mixed", continue_on_error=False)),
        )
    )
    assert [step.get("id") for step in steps[2:]] == ["_under", "with-dash_9", "Mixed"]
    assert steps[3]["timeout-minutes"] == 60
    assert "continue-on-error" not in steps[4]
    assert api.STEP_MINUTES == ci_runner_trust.executor_contract()["jobs"]["execute"]["timeout-minutes"]
    with pytest.raises(ValueError):
        render_steps(_recipe(api.RunStep("true", state=api.StepState("a")), api.RunStep("x", state=api.StepState("a"))))
    with pytest.raises(ValueError):
        render_steps(_recipe(api.RunStep("true", state=api.StepState("self", "steps.self.outcome == 'success'"))))
    with pytest.raises(ValueError):
        render_steps(_recipe(api.RunStep("true", state=None)))


@pytest.mark.feature("protected-execution-step-state")
def test_run_scripts_take_caller_and_step_values_only_through_env() -> None:
    api = _api()
    with pytest.raises(ValueError):
        render_steps(_recipe(api.RunStep('echo "${{ inputs.command }}"')))
    steps = render_steps(
        _recipe(
            _run("first"),
            api.RunStep(
                'echo "$COMMAND" "$HIT"',
                {"COMMAND": "${{ inputs.command }}", "HIT": "hit-${{ steps.first.outputs.hit }}-${{ inputs.pool }}"},
            ),
        )
    )
    assert steps[-1]["env"] == {
        "COMMAND": "${{ inputs.command }}",
        "HIT": "hit-${{ steps.first.outputs.hit }}-${{ inputs.pool }}",
    }
    assert api.INPUTS == frozenset(candidate_contract()["on"]["workflow_call"]["inputs"])


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "env",
    [
        {"LD_PRELOAD": "x"},
        {"LD_LIBRARY_PATH": "x"},
        {"BASH_ENV": "x"},
        {"ENV": "x"},
        {"NODE_OPTIONS": "x"},
        {"GITHUB_TOKEN": "x"},
        {"GITHUB_OUTPUT": "x"},
        {"RUNNER_TEMP": "x"},
        {"PATH": "x"},
        {"SHELLOPTS": "x"},
        {"BASHOPTS": "x"},
        {"PS4": "x"},
        {"IFS": "x"},
        {"PROMPT_COMMAND": "x"},
        {"PYTHONPATH": "x"},
        {"PYTHONSTARTUP": "x"},
        {"PYTHONHOME": "x"},
        {"VALUE": "${{\ninputs.command\n}}"},
        {"bad-name": "x"},
        {"9START": "x"},
        {"VALUE": "${{ github.event.pull_request.title }}"},
        {"VALUE": "${{ secrets.TOKEN }}"},
        {"VALUE": "${{ inputs.other }}"},
        {"VALUE": "${{ steps.later.outputs.x }}"},
        {"VALUE": "${{ steps.first.outputs.x || 'x' }}"},
        {"VALUE": "${{ inputs.command"},
        {"VALUE": 5},
    ],
)
def test_recipe_env_refuses_loader_runner_and_unordered_values(env: dict[str, Any]) -> None:
    api = _api()
    with pytest.raises(ValueError):
        render_steps(_recipe(_run("first"), api.RunStep("true", env), _run("later")))
    with pytest.raises(ValueError):
        api.render_job(_recipe(_run("first"), env=env))


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "name",
    [
        "ENVIRONMENT",
        "MY_PATH",
        "XLD_PRELOAD",
        "PATHS",
        "NODE_OPTION",
        "_private",
        "lower",
        "PYTHONUNBUFFERED",
        "MY_IFS",
    ],
)
def test_recipe_env_accepts_ordinary_names(name: str) -> None:
    api = _api()
    steps = render_steps(_recipe(api.RunStep("true", {name: "value"})))
    assert steps[-1]["env"] == {name: "value"}
    assert api.render_job(_recipe(env={name: "${{ inputs.recipe }}"}))["env"] == {name: "${{ inputs.recipe }}"}


@pytest.mark.feature("protected-execution-step-state")
def test_action_inputs_read_only_earlier_steps() -> None:
    api = _api()
    action = api.ActionStep("actions/setup-python@v5", {"python-version": "${{ steps.first.outputs.version }}"})
    steps = render_steps(_recipe(_run("first"), action))
    assert steps[-1]["with"] == {"python-version": "${{ steps.first.outputs.version }}"}
    with pytest.raises(ValueError):
        render_steps(_recipe(action, _run("first")))
    with pytest.raises(ValueError):
        render_steps(_recipe(api.ActionStep("actions/setup-python@v5", {"python-version": "${{ github.ref }}"})))


@pytest.mark.feature("protected-execution-step-state")
def test_declared_outputs_and_env_map_through_the_recipe_job() -> None:
    api = _api()
    job = api.render_job(
        _recipe(
            _run("plan"),
            _run("refine"),
            env={"SCOPE": "job"},
            outputs={
                "shards": "steps.refine.outputs.shards || steps.plan.outputs.shards",
                "lab_type-gate": "steps.plan.outputs.lab_type-gate",
                "due": "steps.plan.outputs.hit != 'true'",
                "forwarded": "steps.plan.outputs.changed == '0' && 'true' || 'false'",
                "outcome": "steps.refine.outcome",
            },
        )
    )
    assert job["env"] == {"SCOPE": "job"}
    assert job["outputs"] == {
        "shards": "${{ steps.refine.outputs.shards || steps.plan.outputs.shards }}",
        "lab_type-gate": "${{ steps.plan.outputs.lab_type-gate }}",
        "due": "${{ steps.plan.outputs.hit != 'true' }}",
        "forwarded": "${{ steps.plan.outputs.changed == '0' && 'true' || 'false' }}",
        "outcome": "${{ steps.refine.outcome }}",
    }
    assert job["steps"] == render_steps(_recipe(_run("plan"), _run("refine")))
    assert list(job) == ["env", "outputs", "steps"]
    assert api.render_job(_recipe(_run("plan"))) == {"steps": render_steps(_recipe(_run("plan")))}


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    "outputs",
    [
        {"shards": "steps.missing.outputs.shards"},
        {"bad name": "steps.plan.outputs.x"},
        {"9lives": "steps.plan.outputs.x"},
        {"x": "'literal'"},
        {"x": "always()"},
        {"x": "steps.plan.outcome == failure()"},
        {"x": "inputs.command"},
        {"x": 5},
        {5: "steps.plan.outputs.x"},
        {"x": "steps.plan.outputs.a ||"},
        {"x": "${{ steps.plan.outputs.a }}"},
        {"x": ""},
    ],
)
def test_invalid_output_declarations_are_refused(outputs: dict[Any, Any]) -> None:
    with pytest.raises(ValueError):
        _api().render_job(_recipe(_run("plan"), outputs=outputs))


@pytest.mark.feature("protected-execution-step-state")
def test_workflow_call_outputs_chain_the_recipe_jobs_in_order() -> None:
    api = _api()
    calls = api.call_outputs(
        {
            "execute": {"shards": "${{ steps.command.outputs.shards }}", "alpha": "x"},
            "execute_state": {"state_env": "y", "shards": "z"},
        }
    )
    assert calls == {
        "alpha": {"value": "${{ jobs.execute.outputs.alpha }}"},
        "shards": {"value": "${{ jobs.execute.outputs.shards || jobs.execute_state.outputs.shards }}"},
        "state_env": {"value": "${{ jobs.execute_state.outputs.state_env }}"},
    }
    assert list(calls) == ["alpha", "shards", "state_env"]


@pytest.mark.feature("protected-execution-step-state")
def test_candidate_declares_every_producer_output_through_job_and_workflow_call_outputs() -> None:
    contract = candidate_contract()
    calls = contract["on"]["workflow_call"]["outputs"]
    jobs = _declared(contract)
    assert jobs == [
        "execute",
        "execute_toolchain",
        "execute_comparison",
        "execute_composites",
        "execute_state",
        "execute_transfers",
        "execute_services",
        "execute_credentials",
        "execute_long",
        "execute_coverage",
        "execute_queue_check",
        *("execute_" + carrier for carrier in _api().CARRIERS),
    ]
    names = {name for outputs in PRODUCERS.values() for name in outputs} | {"promote"}
    assert len(PRODUCERS) == 17
    assert names == set(_api().OUTPUTS)
    for name in names:
        chain = " || ".join(f"jobs.{job}.outputs.{name}" for job in jobs)
        if name in ("commit", "authoritative"):
            chain = f"inputs.recipe == 'admission' && jobs.admission.outputs.{name} || " + chain
        assert calls[name] == {"value": "${{ " + chain + " }}"}, name
        for job in jobs:
            assert contract["jobs"][job]["outputs"][name] == "${{ steps.command.outputs." + name + " }}", (job, name)
    for job in jobs:
        ids = [
            step["id"]
            for step in contract["jobs"][job]["steps"]
            if step.get("run") == COMMAND or step.get("uses") == "./source/.github/actions/protected-job"
        ]
        assert ids == ["command"], job
    assert calls["state_cleanup"] == {"value": "${{ jobs.execute_state.outputs.state_cleanup }}"}
    assert calls["service_redis"] == {"value": "${{ jobs.execute_services.outputs.service_redis }}"}
    assert calls["runner"] == {"value": "${{ inputs.recipe == 'admission' && jobs.admission.outputs.runner || '' }}"}
    assert set(calls) == names | {
        "runner",
        "state_notes",
        "state_env",
        "state_path",
        "state_scope",
        "state_soft",
        "state_cleanup",
        "service_otel",
        "service_pgvector",
        "service_redis",
    }


@pytest.mark.feature("protected-execution-step-state")
def test_the_state_recipe_carries_native_state_around_the_caller_command() -> None:
    job = candidate_contract()["jobs"]["execute_state"]
    steps = {step["id"]: step for step in job["steps"] if "id" in step}
    assert list(steps) == ["export", "observe", "soft", "judged", "command", "cleanup"]
    assert job["if"] == "${{ needs.admission.outputs.recipe == 'state' }}"
    assert job["env"] == {"STATE_JOB": "job", "STATE_SCOPE": "job"}
    assert '>> "$GITHUB_ENV"' in steps["export"]["run"] and '>> "$GITHUB_PATH"' in steps["export"]["run"]
    assert "state_notes<<STATE_EOF" in steps["export"]["run"]
    assert steps["observe"]["env"] == {"STATE_SCOPE": "step"}
    assert steps["observe"]["timeout-minutes"] == 5
    assert steps["soft"]["continue-on-error"] is True
    assert steps["judged"]["if"] == "${{ steps.soft.outcome == 'failure' }}"
    assert steps["judged"]["env"] == {
        "OUTCOME": "${{ steps.soft.outcome }}",
        "CONCLUSION": "${{ steps.soft.conclusion }}",
    }
    assert steps["cleanup"]["if"] == "${{ always() }}"
    assert select("state", {}) == "recipe=state\nbase=\n"


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize("plant", ["remapped_output", "cleanup_without_always", "command_continues_on_error"])
def test_step_state_plants_are_red(plant: str) -> None:
    contract = candidate_contract()
    job = contract["jobs"]["execute_state"]
    steps = {step["id"]: step for step in job["steps"] if "id" in step}
    if plant == "remapped_output":
        job["outputs"]["state_env"] = "${{ steps.export.outputs.state_env }}"
    elif plant == "cleanup_without_always":
        del steps["cleanup"]["if"]
    else:
        steps["command"]["continue-on-error"] = True
    assert not is_candidate(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})
    assert not ci_branch_lanes.protected_executor(contract)


@pytest.mark.feature("protected-execution-step-state")
@pytest.mark.parametrize(
    ("read", "red"),
    [
        ("${{ needs.select.outputs.shards }}", False),
        ("${{ needs.select.outputs['lab_type-gate'] }}", False),
        ("${{ needs.select.outputs[ 'state_cleanup' ] }}", False),
        ("${{ needs.select.result }}", False),
        ("${{ fromJSON(needs.select.outputs.shards || '[]') }}", False),
        ("${{ toJSON(needs.select.outputs) }}", False),
        ("${{ needs['select'].outputs.shards }}", False),
        ("${{ needs[ 'select' ].outputs['undeclared'] }}", True),
        ("${{ needs['select'].outputs.undeclared }}", True),
        ("${{ needs.select.outputs.undeclared }}", True),
        ("${{ needs.select.outputs['undeclared-name'] }}", True),
        ("${{ needs.select.outputs.shards }} ${{ needs.select.outputs.missing }}", True),
    ],
)
def test_consumers_of_an_executor_caller_read_only_declared_outputs(read: str, red: bool) -> None:
    problems = _graded(_caller(read))
    assert bool(problems) is red
    assert all("does not declare" in problem for problem in problems)


@pytest.mark.feature("protected-execution-step-state")
def test_matrix_and_state_recipe_callers_keep_their_declared_reads() -> None:
    matrix = {"strategy": {"fail-fast": False, "matrix": {"leg": ["a", "b"]}}}
    assert _graded(_caller("${{ needs.select.outputs.legs }}", **matrix)) == []
    state = _caller("${{ needs.select.outputs.state_env }}")
    state["jobs"]["select"]["with"]["recipe"] = "state"
    assert _graded(state) == []
    other = _caller("${{ needs.other.outputs.undeclared }}")
    other["jobs"]["consume"]["needs"] = "select"
    assert _graded(other) == []
    lone = _caller("${{ needs.select.outputs.undeclared }}")
    lone["jobs"]["consume"]["needs"] = "select"
    assert _graded(lone)
    unneeded = _caller("${{ needs.select.outputs.undeclared }}")
    del unneeded["jobs"]["consume"]["needs"]
    assert _graded(unneeded) == []
    dated = _caller("${{ needs.select.outputs.shards }}")
    dated["jobs"]["consume"]["env"] = {"WHEN": date(2026, 12, 5)}
    assert _graded(dated) == []


@pytest.mark.feature("protected-execution-step-state")
def test_callers_in_a_tree_without_the_executor_are_held_to_the_candidate() -> None:
    selecting = _caller("${{ needs.select.outputs.shards }}")
    selecting["jobs"]["select"]["with"]["recipe"] = "command"
    assert ci_runner_trust.check({"caller.yml": selecting}) == []
    assert ci_runner_trust.check({"caller.yml": _caller("${{ needs.select.outputs.undeclared }}")}) == [
        "caller.yml/consume: reads output undeclared of select, which the protected executor does not declare"
    ]


@pytest.mark.feature("protected-execution-step-state")
def test_the_fixture_is_the_candidate_with_hosted_admission_and_runners() -> None:
    fixture = import_module("scripts.ci_executor.fixture")
    contract = candidate_contract()
    hosted = fixture.fixture_contract()
    assert hosted["on"] == contract["on"]
    assert "permissions" not in hosted and "permissions" not in contract
    assert list(hosted["jobs"]) == list(contract["jobs"])
    admission = hosted["jobs"]["admission"]
    assert admission["steps"][:2] == contract["jobs"]["admission"]["steps"][:2]
    assert admission["outputs"] == contract["jobs"]["admission"]["outputs"]
    assert admission["runs-on"] == "ubuntu-latest"
    assert len(admission["steps"]) == 3 and admission["steps"][2]["id"] == "admit"
    assert "secrets." not in json.dumps(admission) and "${{" not in admission["steps"][2]["run"]
    for name in _declared(contract):
        assert hosted["jobs"][name] == contract["jobs"][name] | {"runs-on": "ubuntu-latest"}, name
    trusted = import_module("scripts.ci_executor.authority").TRUSTED
    for name, job in hosted["jobs"].items():
        if "secrets." in json.dumps(job):
            assert job["if"].endswith(f" && {trusted} }}}}"), name
    policy = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    assert ci_runner_trust.check(fixture.workflows(), policy) == []


@pytest.mark.feature("protected-execution-step-state")
def test_the_fixture_and_proof_workflows_are_the_generated_ones() -> None:
    fixture = import_module("scripts.ci_executor.fixture")
    workflows = fixture.workflows()
    assert list(workflows) == [
        "protected-execution.yml",
        "protected-execution-fixture.yml",
        "protected-execution-proof.yml",
    ]
    for name, workflow in list(workflows.items())[1:]:
        text = (ROOT / ".github/workflows" / name).read_text()
        loaded = yaml.safe_load(text)
        loaded = {"on" if key is True else key: value for key, value in loaded.items()}
        assert loaded == workflow, name
        assert text == fixture.text(workflow), name
    for job in workflows["protected-execution-fixture.yml"]["jobs"].values():
        assert job["runs-on"] == "ubuntu-latest"
    proof = workflows["protected-execution-proof.yml"]
    assert proof["on"] == {"workflow_dispatch": None, "push": {"branches": ["diffcheck/protected-execution-*"]}}
    calls = [name for name, job in proof["jobs"].items() if "uses" in job]
    assert calls == PROVEN
    chain = [name for name in PROVEN if name != "skipped"]
    assert [proof["jobs"][name]["needs"] for name in chain[1:]] == chain[:-1]
    assert [proof["jobs"][name]["with"]["recipe"] for name in chain[-3:]] == chain[-3:]
    assert {proof["jobs"][name]["with"]["recipe"] for name in ("carrier", "stray", "overdue")} == {"job"}
    assert proof["jobs"]["skipped"]["if"] == "${{ false }}"
    assert proof["jobs"]["matrix"]["strategy"]["fail-fast"] is False


@pytest.mark.feature("protected-execution-step-state")
def test_the_proof_verify_step_reads_every_expected_observation() -> None:
    fixture = import_module("scripts.ci_executor.fixture")
    verify = fixture.workflows()["protected-execution-proof.yml"]["jobs"]["verify"]
    assert verify["needs"] == PROVEN
    assert verify["if"] == "${{ !cancelled() }}"
    env = verify["steps"][-1]["env"]
    for job, key in fixture.EXPECTED:
        read = "result" if key == "result" else "outputs." + key
        assert env[fixture.variable(job, key)] == "${{ needs." + job + "." + read + " }}"
    assert len(env) == len(fixture.EXPECTED)
    assert fixture.variable("state", "lab_type-gate") == "OBSERVED_STATE_LAB_TYPE_GATE"


@pytest.mark.feature("protected-execution-step-state")
def test_the_proof_verify_accepts_the_expected_observations_and_names_each_difference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture = import_module("scripts.ci_executor.fixture")
    assert fixture.EXPECTED == {
        ("state", "result"): "success",
        ("state", "shards"): '["a","b"]',
        ("state", "lab_type-gate"): "success",
        ("state", "queue_312"): "x" * 16384,
        ("state", "state_notes"): "first line\nsecond line",
        ("state", "state_env"): "env",
        ("state", "state_path"): "path",
        ("state", "state_scope"): "job/step",
        ("state", "state_soft"): "failure/success",
        ("state", "state_cleanup"): "env",
        ("failed", "result"): "failure",
        ("failed", "failed"): "true",
        ("failed", "state_cleanup"): "env",
        ("matrix", "result"): "failure",
        ("matrix", "legs"): "pass",
        ("skipped", "result"): "skipped",
        ("skipped", "legs"): "",
        ("carrier", "result"): "success",
        ("carrier", "forwarded"): "admitted context",
        ("carrier", "collected"): "admitted context",
        ("carrier", "hit"): "true",
        ("stray", "result"): "failure",
        ("overdue", "result"): "failure",
        ("services", "result"): "success",
        ("services", "scope"): "+PONG",
        ("transfers", "result"): "success",
        ("transfers", "restored"): "executor transfer",
        ("credentials", "result"): "success",
        ("credentials", "legs"): "",
    }
    observed = {fixture.variable(job, key): value for (job, key), value in fixture.EXPECTED.items()}
    assert fixture.verify(observed) == []
    wrong = observed | {
        fixture.variable("failed", "state_cleanup"): "",
        fixture.variable("matrix", "legs"): "fail",
        fixture.variable("state", "queue_312"): "y" * 100,
        fixture.variable("services", "scope"): "",
        fixture.variable("transfers", "restored"): "",
        fixture.variable("credentials", "legs"): "leaked",
    }
    del wrong[fixture.variable("state", "state_notes")]
    assert fixture.verify(wrong) == [
        "state queue_312: expected 16384 characters starting 'xxxxxxxxxxxxxxxxxxxx', "
        "observed 100 characters starting 'yyyyyyyyyyyyyyyyyyyy'",
        "state state_notes: expected 'first line\\nsecond line', observed ''",
        "failed state_cleanup: expected 'env', observed ''",
        "matrix legs: expected 'pass', observed 'fail'",
        "services scope: expected '+PONG', observed ''",
        "transfers restored: expected 'executor transfer', observed ''",
        "credentials legs: expected '', observed 'leaked'",
    ]
    assert fixture.verify(observed | {fixture.variable("state", "state_env"): "x" * 80}) == [
        "state state_env: expected 'env', observed '" + "x" * 80 + "'"
    ]
    for name, value in observed.items():
        monkeypatch.setenv(name, value)
    assert fixture.main([]) == 0
    assert capsys.readouterr().out == "Every returned output and result matches\n"
    monkeypatch.setenv(fixture.variable("matrix", "legs"), "fail")
    assert fixture.main([]) == 1
    assert capsys.readouterr().out == "matrix legs: expected 'pass', observed 'fail'\n"
    with pytest.raises(ValueError):
        fixture.main(["--unknown"])
    with pytest.raises(ValueError):
        fixture.main(["--write"])


@pytest.mark.feature("protected-execution-step-state")
def test_the_fixture_writer_regenerates_both_workflows(tmp_path: Path) -> None:
    fixture = import_module("scripts.ci_executor.fixture")
    names = ["protected-execution.yml", "protected-execution-fixture.yml", "protected-execution-proof.yml"]
    assert fixture.write(tmp_path) == [tmp_path / name for name in names]
    for name, workflow in fixture.workflows().items():
        assert (tmp_path / name).read_text() == fixture.text(workflow)
    assert fixture.text(fixture.workflows()["protected-execution-proof.yml"]).startswith(
        "name: Protected execution proof\non:\n"
    )
    written = tmp_path / "written"
    written.mkdir()
    assert fixture.main(["--write", str(written)]) == 0
    assert {path.name for path in written.iterdir()} == set(names)
    words = " ".join(["word"] * 120)
    assert fixture.text({"name": "x", "run": words}) == "name: x\nrun: " + words + "\n"
