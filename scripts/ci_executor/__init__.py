import hashlib
import json
from copy import deepcopy
from typing import Any, cast

from .steps import ActionStep as ActionStep
from .steps import CheckoutStep as CheckoutStep
from .steps import Recipe as Recipe
from .steps import Revision as Revision
from .steps import RunStep as RunStep
from .steps import render_steps as render_steps
from .transfer import DOWNLOAD, SAVE, UPLOAD

RECIPE_NAMES = ("command", "toolchain", "comparison", "composites", "transfers")


def recipe(name: str) -> Recipe:
    command = RunStep('bash --noprofile --norc -eo pipefail -c "$COMMAND"', {"COMMAND": "${{ inputs.command }}"})
    key = "executor-transfer-${{ runner.os }}-${{ github.run_id }}-${{ github.run_attempt }}"
    recipes = {
        "command": Recipe("command", (command,)),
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
        ),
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
        ),
    }
    if name not in RECIPE_NAMES:
        raise ValueError(f"Unknown protected recipe: {name}")
    return recipes[name]


def candidate_contract() -> dict[str, Any]:
    from scripts.ci_runner_trust import executor_contract

    contract = deepcopy(executor_contract())
    contract["on"]["workflow_call"]["inputs"]["recipe"] = {"type": "string", "required": False, "default": "command"}
    admission = contract["jobs"]["admission"]
    admission["steps"][0]["with"]["sparse-checkout"] += "/scripts/ci_executor/\n"
    admission["steps"].insert(
        1,
        {
            "name": "Select the reviewed recipe before admission",
            "id": "select",
            "working-directory": "policy",
            "env": {
                "RECIPE": "${{ inputs.recipe }}",
                "BASE": "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || github.event.before }}",
            },
            "run": 'python3 -m scripts.ci_executor "$RECIPE"',
        },
    )
    admission["outputs"].update({name: "${{ steps.select.outputs." + name + " }}" for name in ("recipe", "base")})
    execute = contract["jobs"]["execute"]
    execute["if"] = "${{ needs.admission.outputs.recipe == 'command' }}"
    for name in RECIPE_NAMES[1:]:
        contract["jobs"]["execute_" + name] = {
            "needs": "admission",
            "if": "${{ needs.admission.outputs.recipe == '" + name + "' }}",
            "runs-on": execute["runs-on"],
            "timeout-minutes": execute["timeout-minutes"],
            "steps": render_steps(recipe(name)),
        }
    return contract


def candidate_digest() -> str:
    return hashlib.sha256(json.dumps(candidate_contract(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def is_candidate(workflow: object) -> bool:
    from .digests import CANDIDATE_DIGEST

    if not isinstance(workflow, dict):
        return False
    shape = {
        "on" if key is True else key: value
        for key, value in cast(dict[object, object], workflow).items()
        if key != "name"
    }
    return shape == candidate_contract() and candidate_digest() == CANDIDATE_DIGEST
