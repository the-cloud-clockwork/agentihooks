import hashlib
import json
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_branch_lanes, ci_runner_classes, ci_runner_trust
from scripts.ci_executor import (
    RunStep,
    candidate_contract,
    candidate_digest,
    is_candidate,
    recipe,
    secret,
)
from scripts.ci_executor.__main__ import main as select_main
from scripts.ci_executor.__main__ import select
from scripts.ci_executor.digests import CANDIDATE_DIGEST
from scripts.ci_executor.steps import render_steps
from tests.test_ci_runner_trust import POLICY

pytestmark = pytest.mark.unit


@pytest.mark.feature("protected-execution-native-recipes")
def test_hosted_native_fixture_is_generated_from_reviewed_recipes() -> None:
    import subprocess
    import sys
    from pathlib import Path

    import yaml

    from scripts.ci_executor import recipe
    from scripts.ci_executor.proof import proof_contract

    fixture = Path(__file__).resolve().parents[1] / ".github/workflows/executor-recipes-proof.yml"
    workflow = yaml.safe_load(fixture.read_text())
    assert workflow == proof_contract()
    rendered = subprocess.check_output(
        [sys.executable, "-m", "scripts.ci_executor.proof"], cwd=fixture.parents[2], text=True
    )
    assert yaml.safe_load(rendered) == workflow
    assert ci_branch_lanes.problems({**workflow, "name": "Proofs"}) == []
    proofs = yaml.load((fixture.parent / "proofs.yml").read_text(), Loader=yaml.BaseLoader)
    assert "executor-recipes" in proofs["on"]["workflow_dispatch"]["inputs"]["proof"]["options"]
    assert proofs["jobs"]["executor-recipes"] == {
        "if": "inputs.proof == 'executor-recipes'",
        "uses": "./.github/workflows/executor-recipes-proof.yml",
        "with": {"commit": "${{ github.sha }}", "base": "${{ inputs.base }}"},
    }
    assert "recipe_commit" not in proofs["on"]["workflow_dispatch"]["inputs"]
    for name in ("toolchain", "comparison", "composites"):
        job = workflow["jobs"][name]
        assert job["runs-on"] == ci_runner_trust.home("standard" if name == "toolchain" else "light")
        assert job["steps"][:-1] == render_steps(recipe(name))[:-1]


def test_credentials_read_secrets_only_as_workflow_expressions() -> None:
    credentials = recipe("credentials").steps[0]
    assert isinstance(credentials, RunStep)
    assert secret("GITHUB_TOKEN") == "${{ secrets.GITHUB_TOKEN }}"
    assert {name: credentials.env[name] for name in ("SONAR_HOST_URL", "SONAR_TOKEN")} == {
        "SONAR_HOST_URL": "${{ secrets.SONAR_HOST_URL }}",
        "SONAR_TOKEN": "${{ secrets.SONAR_TOKEN }}",
    }


@pytest.mark.feature("protected-execution-native-recipes")
def test_the_command_only_contract_is_refused_by_all_runner_validators() -> None:
    contract = ci_runner_trust.executor_contract()
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})
    table = {
        f"{ci_runner_trust.EXECUTOR_FILE}/admission": "light",
        f"{ci_runner_trust.EXECUTOR_FILE}/execute": "admitted",
    }
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, POLICY)
    assert not ci_branch_lanes.protected_executor(contract)


@pytest.mark.feature("protected-execution-native-recipes")
def test_a_superseded_rendering_is_accepted_only_while_its_digest_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    digests = import_module("scripts.ci_executor.digests")
    assert digests.PREVIOUS_DIGEST != "a8c108d6b50931315ceb6bed547cbf145c4b6850d5c0d681e422bf93b645242d"
    contract = candidate_contract()
    contract["jobs"]["execute"]["timeout-minutes"] = 59
    assert not is_candidate(contract)
    assert not ci_branch_lanes.protected_executor(contract)
    digest = hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    monkeypatch.setattr(digests, "PREVIOUS_DIGEST", digest)
    assert is_candidate(contract)
    assert ci_branch_lanes.protected_executor(contract)


@pytest.mark.feature("protected-execution-native-recipes")
def test_candidate_renders_ordered_native_setup_actions() -> None:
    contract = candidate_contract()
    steps = contract["jobs"]["execute_toolchain"]["steps"]
    assert [step["uses"] for step in steps if "uses" in step] == [
        "actions/checkout@v4",
        "actions/setup-python@v5",
        "astral-sh/setup-uv@v10.2.0",
        "azure/setup-helm@v4",
        "docker/setup-buildx-action@v3",
    ]
    assert steps[1]["run"] == 'test "$(git rev-parse HEAD)" = "$ADMITTED"'


@pytest.mark.feature("protected-execution-native-recipes")
def test_recipe_preserves_explicit_checkout_sources_and_action_inputs() -> None:
    api = import_module("scripts.ci_executor")
    recipe = api.Recipe(
        "reviewed",
        (
            api.CheckoutStep(api.Revision.BASE, "base", {"fetch-depth": 2, "filter": "blob:none"}),
            api.CheckoutStep(api.Revision.PROTECTED, "protected", {"sparse-checkout-cone-mode": False}),
            api.ActionStep(
                "./tests/fixtures/ci_executor/local", {"message": "protected"}, api.Revision.PROTECTED, "protected"
            ),
            api.ActionStep("./tests/fixtures/ci_executor/local", {"message": "admitted"}, api.Revision.HEAD, "source"),
            api.RunStep('printf "%s" "$VALUE"', {"VALUE": "literal"}, "bash", "source"),
        ),
    )
    steps = render_steps(recipe)
    checkouts = [step["with"] for step in steps if step.get("uses") == "actions/checkout@v4"]
    assert checkouts[1]["fetch-depth"] == 2
    assert checkouts[1]["filter"] == "blob:none"
    assert checkouts[1]["ref"] == "${{ needs.admission.outputs.base }}"
    assert checkouts[2]["ref"] == "${{ job.workflow_sha }}"
    assert checkouts[2]["repository"] == "the-cloud-clockwork/agentihooks"
    assert checkouts[2]["sparse-checkout-cone-mode"] is False
    assert all(checkout["persist-credentials"] is False for checkout in checkouts)
    local = [step for step in steps if str(step.get("uses", "")).startswith("./")]
    assert [step["uses"] for step in local] == [
        "./protected/tests/fixtures/ci_executor/local",
        "./source/tests/fixtures/ci_executor/local",
    ]
    assert [step["with"]["message"] for step in local] == ["protected", "admitted"]
    assert steps[-1] == {
        "run": 'printf "%s" "$VALUE"',
        "env": {"VALUE": "literal"},
        "shell": "bash",
        "working-directory": "source",
    }


@pytest.mark.feature("protected-execution-native-recipes")
@pytest.mark.parametrize(
    "path", [".", "source", "source/other", "policy", "policy/other", "../escape", "/absolute", ".github"]
)
def test_second_checkout_cannot_replace_the_execution_or_policy_root(path: str) -> None:
    api = import_module("scripts.ci_executor")
    with pytest.raises(ValueError):
        render_steps(api.Recipe("reviewed", (api.CheckoutStep(api.Revision.BASE, path),)))


@pytest.mark.feature("protected-execution-native-recipes")
@pytest.mark.parametrize("source", [None, "base", "missing"])
def test_local_actions_require_the_declared_admitted_or_protected_checkout(source: str | None) -> None:
    api = import_module("scripts.ci_executor")
    action = api.ActionStep("./tests/fixtures/ci_executor/local", {}, source, "source")
    with pytest.raises(ValueError):
        render_steps(api.Recipe("reviewed", (action,)))


@pytest.mark.feature("protected-execution-native-recipes")
@pytest.mark.parametrize(
    ("revision", "checkout", "message"),
    [
        ("BASE", "source", "Local actions need an explicit admitted or protected revision"),
        ("PROTECTED", "source", "The local action source was not checked out at its declared revision"),
        ("HEAD", "undeclared", "The local action source was not checked out at its declared revision"),
    ],
)
def test_local_actions_reach_each_revision_refusal(revision: str, checkout: str, message: str) -> None:
    api = import_module("scripts.ci_executor")
    action = api.ActionStep("./tests/fixtures/ci_executor/local", {}, api.Revision[revision], checkout)
    with pytest.raises(ValueError, match=message):
        render_steps(api.Recipe("reviewed", (action,)))


@pytest.mark.feature("protected-execution-native-recipes")
def test_exact_candidate_contract_is_accepted_by_all_runner_validators() -> None:
    contract = candidate_contract()
    table = {
        f"{ci_runner_trust.EXECUTOR_FILE}/{name}": "light" if name == "admission" else "admitted"
        for name in contract["jobs"]
    }
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract}) == []
    assert ci_runner_classes.check({ci_runner_trust.EXECUTOR_FILE: contract}, table, POLICY) == []
    assert ci_branch_lanes.protected_executor(contract)
    assert candidate_digest() == CANDIDATE_DIGEST
    assert candidate_contract() == contract
    contract["jobs"]["execute_toolchain"]["steps"].clear()
    assert candidate_contract()["jobs"]["execute_toolchain"]["steps"]


@pytest.mark.feature("protected-execution-native-recipes")
def test_candidate_requires_its_announced_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    contract = candidate_contract()
    monkeypatch.setattr(import_module("scripts.ci_executor.digests"), "CANDIDATE_DIGEST", "0" * 64)
    assert not is_candidate(contract)


@pytest.mark.feature("protected-execution-native-recipes")
@pytest.mark.parametrize("plant", ["missing_guard", "admission_ref", "root_overwrite", "unregistered_recipe"])
def test_candidate_provenance_plants_are_red(plant: str) -> None:
    contract = candidate_contract()
    if plant == "missing_guard":
        del contract["jobs"]["execute_toolchain"]["steps"][1]
    elif plant == "admission_ref":
        contract["jobs"]["admission"]["steps"][0]["with"]["ref"] = "${{ github.sha }}"
    elif plant == "root_overwrite":
        contract["jobs"]["execute_comparison"]["steps"][2]["with"]["path"] = "source"
    else:
        contract["on"]["workflow_call"]["inputs"]["recipe"]["default"] = "unregistered"
    assert not is_candidate(contract)
    assert ci_runner_trust.check({ci_runner_trust.EXECUTOR_FILE: contract})
    assert not ci_branch_lanes.protected_executor(contract)


@pytest.mark.feature("protected-execution-native-recipes")
def test_recipe_selector_requires_a_finite_name_and_an_explicit_base() -> None:
    assert select("toolchain", {}) == "recipe=toolchain\nbase=\n"
    assert select("comparison", {"BASE": "b" * 40}) == "recipe=comparison\nbase=" + "b" * 40 + "\n"
    with pytest.raises(ValueError):
        select("${{ inputs.steps }}", {})
    with pytest.raises(ValueError):
        select("comparison", {})
    with pytest.raises(ValueError):
        select("comparison", {"BASE": "refs/heads/dev"})


@pytest.mark.feature("protected-execution-native-recipes")
def test_recipe_selector_writes_only_reviewed_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("BASE", "b" * 40)
    expected = "recipe=comparison\nbase=" + "b" * 40 + "\n"
    assert select_main(["comparison"]) == 0
    assert output.read_text() == expected
    with pytest.raises(ValueError):
        select_main(["unregistered"])
    assert output.read_text() == expected
    with pytest.raises(ValueError):
        select_main([])
    monkeypatch.setattr("sys.argv", ["selector", "command"])
    assert select_main() == 0
    assert output.read_text() == expected + "recipe=command\nbase=\n"


@pytest.mark.feature("protected-execution-native-recipes")
def test_merge_group_comparison_uses_its_explicit_base_commit() -> None:
    step = candidate_contract()["jobs"]["admission"]["steps"][1]
    assert (
        step["env"]["BASE"]
        == "${{ github.event.pull_request.base.sha || github.event.merge_group.base_sha || github.event.before }}"
    )
    assert select("comparison", {"BASE": "c" * 40}) == "recipe=comparison\nbase=" + "c" * 40 + "\n"


@pytest.mark.feature("protected-execution-native-recipes")
@pytest.mark.parametrize(
    "uses", ["actions/checkout@v4", "actions/setup-python@${{ inputs.version }}", "unknown/action@v1"]
)
def test_native_action_identity_cannot_replace_checkout_or_be_dynamic(uses: str) -> None:
    api = import_module("scripts.ci_executor")
    with pytest.raises(ValueError):
        render_steps(api.Recipe("reviewed", (api.ActionStep(uses),)))


@pytest.mark.feature("protected-execution-native-recipes")
def test_checkout_sources_cannot_be_overridden_by_action_options() -> None:
    api = import_module("scripts.ci_executor")
    for options in (
        {"repository": "other/repository"},
        {"ref": "dev"},
        {"path": "source"},
        {"persist-credentials": True},
    ):
        with pytest.raises(ValueError):
            render_steps(api.Recipe("reviewed", (api.CheckoutStep(api.Revision.HEAD, "head", options),)))
    with pytest.raises(TypeError):
        api.ActionStep("actions/setup-python@v5", runner="ubuntu-latest")


@pytest.mark.feature("protected-execution-native-recipes")
def test_checkout_destinations_cannot_overlap() -> None:
    api = import_module("scripts.ci_executor")
    with pytest.raises(ValueError):
        render_steps(
            api.Recipe(
                "reviewed",
                (api.CheckoutStep(api.Revision.BASE, "base"), api.CheckoutStep(api.Revision.HEAD, "base/nested")),
            )
        )


@pytest.mark.feature("protected-execution-admission-only")
def test_admission_selects_no_executor_and_returns_only_its_decision() -> None:
    import re

    from scripts.ci_lab.expressions import holds

    assert select("admission", {}) == "recipe=admission\nbase=\n"
    contract = candidate_contract()
    called = contract["on"]["workflow_call"]
    assert called["inputs"]["recipe"]["default"] == "command"
    for name in ("runner", "commit", "authoritative"):
        assert called["outputs"][name]["value"].startswith(
            "${{ inputs.recipe == 'admission' && jobs.admission.outputs." + name
        )
    for name, job in contract["jobs"].items():
        if name != "admission":
            for runner in ("anton-oss-light", "ubuntu-latest"):
                context = {"recipe": "admission", "runner": runner}
                condition = re.sub(
                    r"contains\(fromJSON\('([^']+)'\), needs\.admission\.outputs\.(recipe|runner)\)",
                    lambda match: "true" if context[match[2]] in json.loads(match[1]) else "false",
                    job["if"],
                )
                assert not holds(condition, {"needs.admission.outputs.recipe": "admission"}), name
    assert "execute_admission" not in contract["jobs"]
