import hashlib
import json
from copy import deepcopy
from typing import Any, cast

from .authority import Authority, authorized
from .budgets import Budget
from .carriers import ACTION, CARRIERS, MINUTES, SERVED, selection
from .services import OTEL_COLLECTOR, PGVECTOR, REDIS, service
from .services import Service as Service
from .state import INPUTS as INPUTS
from .state import STEP_MINUTES as STEP_MINUTES
from .state import StepState as StepState
from .state import call_outputs as call_outputs
from .steps import ActionStep as ActionStep
from .steps import CheckoutStep as CheckoutStep
from .steps import Recipe as Recipe
from .steps import Revision as Revision
from .steps import RunStep as RunStep
from .steps import render_job as render_job
from .steps import render_steps as render_steps
from .transfer import DOWNLOAD, SAVE, UPLOAD

RECIPE_NAMES = (
    "command",
    "toolchain",
    "comparison",
    "composites",
    "state",
    "transfers",
    "services",
    "credentials",
    "long",
    "coverage",
    "queue_check",
    *CARRIERS,
)
SONAR = ("SONAR_HOST_URL", "SONAR_TOKEN")
OUTPUTS = (
    "analysis",
    "attempt",
    "authoritative",
    "base",
    "bases",
    "branch",
    "browser",
    "collected",
    "commit",
    "count",
    "due",
    "durations",
    "events",
    "failed",
    "features",
    "forwarded",
    "grader",
    "hit",
    "hive_join",
    "key",
    "lab_docs",
    "lab_lint",
    "lab_mutation",
    "lab_sandbox",
    "lab_semgrep",
    "lab_shard-check",
    "lab_sonar",
    "lab_test-count",
    "lab_type-gate",
    "lab_unit",
    "lab_unit-selected",
    "lab_writer-lock",
    "legs",
    "matrix",
    "paths",
    "probe",
    "probe_shards",
    "promote",
    "queue_312",
    "queue_legs",
    "queued",
    "requeue",
    "restored",
    "reused",
    "run",
    "scope",
    "selection",
    "shards",
    "sonar",
    "source",
    "stats_parts",
    "tick",
)
EXPORT = (
    'mkdir -p "$RUNNER_TEMP/state-bin"\n'
    "printf '#!/usr/bin/env bash\\necho path\\n' > \"$RUNNER_TEMP/state-bin/state-tool\"\n"
    'chmod +x "$RUNNER_TEMP/state-bin/state-tool"\n'
    'echo "$RUNNER_TEMP/state-bin" >> "$GITHUB_PATH"\n'
    'echo "STATE_EXPORTED=env" >> "$GITHUB_ENV"\n'
    "printf 'state_notes<<STATE_EOF\\nfirst line\\nsecond line\\nSTATE_EOF\\n' >> \"$GITHUB_OUTPUT\"\n"
)
OBSERVE = (
    "printf 'state_env=%s\\nstate_path=%s\\nstate_scope=%s/%s\\n' "
    '"$STATE_EXPORTED" "$(state-tool)" "$STATE_JOB" "$STATE_SCOPE" >> "$GITHUB_OUTPUT"\n'
)
JUDGE = 'printf \'state_soft=%s/%s\\n\' "$OUTCOME" "$CONCLUSION" >> "$GITHUB_OUTPUT"\n'
CLEANUP = 'printf \'state_cleanup=%s\\n\' "${STATE_EXPORTED:-missing}" >> "$GITHUB_OUTPUT"\n'


def secret(name: str) -> str:
    return "${{ secrets." + name + " }}"


def _state_recipe(command: RunStep, relay: dict[str, str]) -> Recipe:
    return Recipe(
        "state",
        (
            RunStep(EXPORT, state=StepState("export")),
            RunStep(OBSERVE, {"STATE_SCOPE": "step"}, state=StepState("observe", timeout_minutes=5)),
            RunStep("exit 1", state=StepState("soft", continue_on_error=True)),
            RunStep(
                JUDGE,
                {"OUTCOME": "${{ steps.soft.outcome }}", "CONCLUSION": "${{ steps.soft.conclusion }}"},
                state=StepState("judged", "steps.soft.outcome == 'failure'"),
            ),
            command,
            RunStep(CLEANUP, state=StepState("cleanup", "always()")),
        ),
        {"STATE_JOB": "job", "STATE_SCOPE": "job"},
        relay
        | {
            "state_notes": "steps.export.outputs.state_notes",
            "state_env": "steps.observe.outputs.state_env",
            "state_path": "steps.observe.outputs.state_path",
            "state_scope": "steps.observe.outputs.state_scope",
            "state_soft": "steps.judged.outputs.state_soft",
            "state_cleanup": "steps.cleanup.outputs.state_cleanup",
        },
    )


def _carrier(name: str, held: Authority, relay: dict[str, str]) -> Recipe:
    inputs = {"context": "${{ inputs.command }}"} | {
        secret_name: secret(secret_name) for secret_name in sorted(held.secrets)
    }
    return Recipe(
        name,
        (ActionStep(ACTION, inputs, Revision.HEAD, "source", state=StepState("command")),),
        outputs=relay,
        authority=held,
        budget=Budget(MINUTES, caller=True),
        services=tuple(service(entry) for entry in SERVED.get(name, ())),
        source={"sparse-checkout": ".github"},
        restored=True,
    )


def recipe(name: str) -> Recipe:
    if name == "admission":
        return Recipe("admission", ())
    command = RunStep(
        'bash --noprofile --norc -eo pipefail -c "$COMMAND"',
        {"COMMAND": "${{ inputs.command }}"},
        state=StepState("command"),
    )
    relay = {output: "steps.command.outputs." + output for output in OUTPUTS}
    key = "executor-transfer-${{ runner.os }}-${{ github.run_id }}-${{ github.run_attempt }}"
    recipes = {
        "command": Recipe("command", (command,), outputs=relay),
        "toolchain": Recipe(
            "toolchain",
            (
                ActionStep("actions/setup-python@v5", {"python-version": "3.12"}),
                ActionStep("astral-sh/setup-uv@v10.2.0", {"version": "0.12.23", "enable-cache": False}),
                ActionStep("azure/setup-helm@v4", {"version": "v3.18.6"}),
                ActionStep(
                    "docker/setup-buildx-action@v3",
                    {"driver": "docker-container", "driver-opts": "network=host\nimage=moby/buildkit:buildx-stable-1"},
                ),
                command,
            ),
            outputs=relay,
        ),
        "comparison": Recipe(
            "comparison",
            (
                CheckoutStep(Revision.HEAD, "head", {"fetch-depth": 0, "filter": "blob:none"}),
                CheckoutStep(Revision.BASE, "base", {"fetch-depth": 2}),
                CheckoutStep(
                    Revision.PROTECTED,
                    "protected",
                    {"sparse-checkout": "scripts\ntests/fixtures/ci_executor", "sparse-checkout-cone-mode": False},
                ),
                command,
            ),
            outputs=relay,
        ),
        "composites": Recipe(
            "composites",
            (
                CheckoutStep(Revision.PROTECTED, "protected"),
                ActionStep("./tests/fixtures/ci_executor/local", {"message": "admitted"}, Revision.HEAD, "source"),
                ActionStep(
                    "./tests/fixtures/ci_executor/local", {"message": "protected"}, Revision.PROTECTED, "protected"
                ),
                command,
            ),
            outputs=relay,
        ),
        "state": _state_recipe(command, relay),
        "transfers": Recipe(
            "transfers",
            (
                CheckoutStep(
                    Revision.PROTECTED,
                    "protected",
                    {"sparse-checkout": ".github/actions", "sparse-checkout-cone-mode": False},
                ),
                RunStep(
                    'mkdir -p transfer cache && echo "executor transfer $GITHUB_RUN_ID"'
                    " | tee transfer/payload transfer/.hidden > cache/payload"
                ),
                ActionStep(
                    "./.github/actions/retry-upload",
                    {
                        "name": "executor-transfer",
                        "path": "source/transfer",
                        "retention-days": 1,
                        "include-hidden-files": True,
                        "if-no-files-found": "error",
                    },
                    Revision.PROTECTED,
                    "protected",
                ),
                ActionStep(
                    "./.github/actions/retry-download",
                    {"name": "executor-transfer", "path": "source/received"},
                    Revision.PROTECTED,
                    "protected",
                ),
                ActionStep(
                    "./.github/actions/pattern-download",
                    {"pattern": "executor-transfer", "path": "source/patterned", "separate": True},
                    Revision.PROTECTED,
                    "protected",
                ),
                ActionStep(DOWNLOAD, {"pattern": "executor-transfer", "path": "source/native", "merge-multiple": True}),
                ActionStep(
                    "./.github/actions/retry-cache",
                    {"key": key, "path": "source/cache", "fail-on-cache-miss": False},
                    Revision.PROTECTED,
                    "protected",
                ),
                ActionStep(SAVE, {"key": key, "path": "source/cache"}),
                RunStep("rm -rf cache"),
                ActionStep(
                    "./.github/actions/retry-cache",
                    {"key": key, "path": "source/cache", "fail-on-cache-miss": True},
                    Revision.PROTECTED,
                    "protected",
                ),
                RunStep(
                    "cmp transfer/.hidden received/.hidden && for copy in received/payload"
                    ' patterned/executor-transfer/payload native/payload cache/payload; do cmp transfer/payload "$copy"; done'
                ),
                command,
                ActionStep(
                    UPLOAD,
                    {
                        "name": "executor-transfer-command",
                        "path": "source/transfer",
                        "retention-days": 1,
                        "if-no-files-found": "warn",
                        "overwrite": True,
                    },
                ),
            ),
            outputs=relay,
        ),
        "services": Recipe(
            "services",
            (
                RunStep(
                    "printf 'service_otel=%s\\nservice_pgvector=%s\\nservice_redis=%s\\n' "
                    '"$OTEL_ID" "$PGVECTOR_ID" "$REDIS_ID" >> "$GITHUB_OUTPUT"',
                    {
                        "OTEL_ID": "${{ job.services.otel-collector.id }}",
                        "PGVECTOR_ID": "${{ job.services.pgvector.id }}",
                        "REDIS_ID": "${{ job.services.redis.id }}",
                    },
                    state=StepState("services"),
                ),
                command,
            ),
            outputs=relay
            | {
                "service_otel": "steps.services.outputs.service_otel",
                "service_pgvector": "steps.services.outputs.service_pgvector",
                "service_redis": "steps.services.outputs.service_redis",
            },
            services=(service(OTEL_COLLECTOR), service(PGVECTOR), service(REDIS)),
        ),
        "credentials": Recipe(
            "credentials",
            (
                RunStep(
                    command.run,
                    {**command.env, **{name: secret(name) for name in SONAR}},
                    state=command.state,
                ),
            ),
            outputs=relay,
            authority=Authority("read", frozenset(SONAR)),
        ),
    }
    recipes.update(
        {
            "long": Recipe("long", (command,), outputs=relay, budget=Budget(120)),
            "coverage": Recipe("coverage", (command,), outputs=relay, budget=Budget(60, dev_push=90)),
            "queue_check": Recipe("queue_check", (command,), outputs=relay, budget=Budget(60, merge_group=42)),
            **{carrier: _carrier(carrier, held, relay) for carrier, held in CARRIERS.items()},
        }
    )
    if name not in RECIPE_NAMES:
        raise ValueError(f"Unknown protected recipe: {name}")
    return recipes[name]


def candidate_contract() -> dict[str, Any]:
    from scripts.ci_runner_trust import executor_contract

    contract = deepcopy(executor_contract())
    contract["on"]["workflow_call"]["inputs"]["recipe"] = {"type": "string", "required": False, "default": "command"}
    admission = contract["jobs"]["admission"]
    admission["permissions"] = contract.pop("permissions")
    admission["steps"][0]["with"]["sparse-checkout"] += "/scripts/ci_executor/\n"
    admission["steps"].insert(
        1,
        {
            "name": "Select the reviewed recipe before admission",
            "id": "select",
            "working-directory": "policy",
            "env": {
                "RECIPE": "${{ inputs.recipe }}",
                "COMMAND": "${{ inputs.command }}",
                "BASE": "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || github.event.before }}",
            },
            "run": 'python3 -m scripts.ci_executor "$RECIPE"',
        },
    )
    admission["outputs"].update(
        {name: "${{ steps.select.outputs." + name + " }}" for name in ("recipe", "base", "minutes")}
    )
    admission["outputs"]["authoritative"] = "${{ steps.admit.outputs.authoritative }}"
    execute = contract["jobs"]["execute"]
    execute["timeout-minutes"] = recipe("command").budget.expression()
    execute["if"] = "${{ needs.admission.outputs.recipe == 'command' }}"
    execute["steps"][-1]["id"] = "command"
    execute["outputs"] = render_job(recipe("command"))["outputs"]
    for name in RECIPE_NAMES[1:]:
        contract["jobs"]["execute_" + name] = {
            "needs": "admission",
            "if": selection(name),
            "runs-on": execute["runs-on"],
            "timeout-minutes": recipe(name).budget.expression(),
            **render_job(recipe(name)),
        }
    contract["on"]["workflow_call"]["outputs"] = call_outputs(
        {name: job["outputs"] for name, job in contract["jobs"].items() if name != "admission"}
    )
    outputs = contract["on"]["workflow_call"]["outputs"]
    for name in ("runner", "commit", "authoritative"):
        fallback = outputs[name]["value"][4:-3] if name in outputs else "''"
        outputs[name] = {
            "value": "${{ inputs.recipe == 'admission' && jobs.admission.outputs." + name + " || " + fallback + " }}"
        }
    return authorized(
        contract,
        {
            "execute": recipe("command").authority,
            **{"execute_" + name: recipe(name).authority for name in RECIPE_NAMES[1:]},
        },
    )


def candidate_digest() -> str:
    return hashlib.sha256(json.dumps(candidate_contract(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def is_candidate(workflow: object) -> bool:
    from .digests import CANDIDATE_DIGEST, PREVIOUS_DIGEST

    if not isinstance(workflow, dict):
        return False
    shape = {
        "on" if key is True else key: value
        for key, value in cast(dict[object, object], workflow).items()
        if key != "name"
    }
    if shape == candidate_contract() and candidate_digest() == CANDIDATE_DIGEST:
        return True
    try:
        canonical = json.dumps(shape, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    return hashlib.sha256(canonical.encode()).hexdigest() == PREVIOUS_DIGEST
