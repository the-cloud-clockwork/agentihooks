import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from scripts import ci_executor, ci_runner_trust
from scripts.ci_executor import authority, report

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ACTORS = ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"]
APP = {name: "${{ secrets." + name + " }}" for name in ci_runner_trust.EXECUTOR_SECRETS}
SONAR = {name: "${{ secrets." + name + " }}" for name in ("SONAR_HOST_URL", "SONAR_TOKEN")}
SHAPE = f"tests.yml/unit: protected execution is called only at {ci_runner_trust.EXECUTOR_CALL} with a class pool and the App secrets"
GUARD = "publish: secret or write authority runs only behind the trusted admission guard"
MINTED = "publish: an execution App token comes from an existing App pair and names permissions within its profile"
LOGIN = {
    "uses": "docker/login-action@v3",
    "with": {"registry": "ghcr.io", "username": "${{ github.actor }}", "password": "${{ secrets.GITHUB_TOKEN }}"},
}
MINT = {
    "id": "app-token",
    "uses": "actions/create-github-app-token@v3.2.0",
    "with": {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-actions": "read",
    },
}


def workflows(root: Path = ROOT) -> dict[str, dict[Any, Any]]:
    return {
        path.name: cast(dict[Any, Any], yaml.safe_load(path.read_text()) or {})
        for path in sorted((root / ".github/workflows").iterdir())
        if path.suffix in (".yml", ".yaml")
    }


def installed() -> dict[str, Any]:
    return deepcopy(ci_runner_trust.executor_contract())


def guarded(permissions: dict[str, str], *steps: dict[str, Any]) -> dict[str, Any]:
    return {
        "needs": "admission",
        "if": "${{ " + authority.TRUSTED + " }}",
        "runs-on": ci_runner_trust.ADMITTED_RUNNER,
        "permissions": permissions,
        "steps": list(steps),
    }


def joined(job: dict[str, Any], *declared: str) -> dict[str, Any]:
    contract = installed()
    contract["jobs"]["publish"] = job
    contract["on"]["workflow_call"]["secrets"].update({name: {"required": False} for name in declared})
    return contract


def call(recipe: str, secrets: object, permissions: object = None) -> list[str]:
    job: dict[str, Any] = {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "with": {"pool": "standard", "command": "make", "recipe": recipe},
        "secrets": secrets,
    }
    if permissions is not None:
        job["permissions"] = permissions
    workflows = {
        ci_runner_trust.EXECUTOR_FILE: ci_executor.candidate_contract(),
        "tests.yml": {"on": {"push": {}}, "jobs": {"unit": job}},
    }
    return ci_runner_trust.check(workflows, ACTORS)


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_profiles_are_the_finite_distinct_minimum_maps() -> None:
    assert authority.PROFILES == {
        "read": {"contents": "read"},
        "read-actions": {"actions": "read", "contents": "read"},
        "read-checks": {"actions": "read", "checks": "read", "contents": "read"},
        "read-pull-requests": {"actions": "read", "contents": "read", "pull-requests": "read"},
        "dispatch": {"actions": "write"},
        "write-actions": {"actions": "write", "contents": "read"},
        "write-checks": {"checks": "write", "contents": "read"},
        "write-contents": {"contents": "write"},
        "write-issues": {"contents": "read", "issues": "write"},
        "write-packages": {"contents": "read", "packages": "write"},
        "publish-charts": {"actions": "read", "checks": "read", "contents": "read", "packages": "write"},
        "publish-pages": {"contents": "read", "id-token": "write", "pages": "write"},
    }
    maps = [json.dumps(profile, sort_keys=True) for profile in authority.PROFILES.values()]
    assert len(set(maps)) == len(maps)


@pytest.mark.feature("protected-execution-permission-profiles")
def test_every_public_job_authority_is_a_minimum_profile_with_catalogued_secrets() -> None:
    holdings = report.inventory(workflows())
    assert holdings
    assert report.coverage_problems(holdings) == []
    assert {holding.profile for holding in holdings} <= set(authority.PROFILES)


@pytest.mark.feature("dev-log-page")
def test_only_the_publishing_job_of_the_pages_holds_the_publish_pages_set() -> None:
    holders = [
        f"{file}/{name}"
        for file, workflow in workflows().items()
        for name, job in workflow["jobs"].items()
        if job.get("permissions", workflow.get("permissions")) == authority.PROFILES["publish-pages"]
    ]
    assert holders == ["pages.yml/deploy"]


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_inventory_reads_each_public_job_profile_and_secrets() -> None:
    public = "${{ trusted && 'anton-oss-light' || 'ubuntu-latest' }}"
    fixture = {
        "b.yml": {
            "jobs": {
                "odd": {
                    "runs-on": "anton-oss-batch",
                    "permissions": {"deployments": "write"},
                    "steps": [{"run": "echo ${{ secrets.UNKNOWN_KEY }}"}],
                },
                "broken": "not a job",
            }
        },
        "a.yml": {
            "permissions": {"contents": "read"},
            "jobs": {
                "hosted": {"runs-on": "ubuntu-latest", "permissions": {"contents": "write"}},
                "inherit": {
                    "runs-on": public,
                    "steps": [{"run": "make", "env": {"KEY": "${{ secrets.SONAR_TOKEN }}"}}],
                },
                "own": {
                    "runs-on": ["anton-oss"],
                    "permissions": {"contents": "read", "packages": "write"},
                    "steps": [LOGIN],
                },
            },
        },
    }
    holdings = report.inventory(fixture)
    assert holdings == [
        report.Holding("a.yml/inherit", False, "read", ("SONAR_TOKEN",)),
        report.Holding("a.yml/own", True, "write-packages", ("GITHUB_TOKEN",)),
        report.Holding("b.yml/odd", True, None, ("UNKNOWN_KEY",)),
    ]
    assert report.coverage_problems(holdings) == [
        "b.yml/odd: its permissions have no protected profile",
        "b.yml/odd: UNKNOWN_KEY is outside the named secret catalogue",
    ]


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_notification_login_belongs_to_the_access_audit_alone() -> None:
    login = "NTFY_WRITER_PASSWORD"
    audit, other = (report.Holding(job, False, "read", (login,)) for job in ("access-audit.yml/audit", "a.yml/audit"))
    assert report.coverage_problems([audit]) == []
    assert report.coverage_problems([other]) == [f"a.yml/audit: {login} is outside the named secret catalogue"]
    assert login not in authority.SECRETS


@pytest.mark.feature("protected-execution-permission-profiles")
def test_an_authority_names_a_profile_and_catalogued_secrets_only() -> None:
    assert authority.Authority() == authority.Authority("read", frozenset())
    assert authority.Authority().permissions == {"contents": "read"}
    assert not authority.Authority().privileged
    assert authority.Authority("write-packages").privileged
    assert authority.Authority("read", frozenset({"SONAR_TOKEN"})).privileged
    assert authority.Authority(authority.CALLER).permissions == {}
    assert not authority.Authority(authority.CALLER).privileged
    assert authority.Authority(authority.CALLER, frozenset({"SONAR_TOKEN"})).privileged
    permissions = authority.Authority("write-packages").permissions
    permissions["contents"] = "write"
    assert authority.PROFILES["write-packages"]["contents"] == "read"
    for profile, secrets in (
        ("write-all", frozenset[str]()),
        ("read", frozenset({"GITHUB_TOKEN"})),
        ("read", frozenset({"OTHER"})),
    ):
        with pytest.raises(ValueError):
            authority.Authority(profile, secrets)


@pytest.mark.feature("protected-execution-permission-profiles")
def test_a_recipe_call_needs_the_caller_to_grant_its_profile() -> None:
    ceiling = "tests.yml/unit: protected execution needs the caller to grant contents read"
    assert call("toolchain", APP, {"packages": "write"}) == [ceiling]
    assert call("toolchain", APP, {"contents": "none"}) == [ceiling]
    assert call("toolchain", APP, {"contents": "read", "packages": "write"}) == []
    assert call("toolchain", APP, "write-all") == []
    assert call("toolchain", APP) == []


@pytest.mark.feature("protected-execution-named-secrets")
def test_a_recipe_call_passes_exactly_its_named_secrets() -> None:
    assert call("credentials", {**APP, **SONAR}) == []
    assert call("credentials", APP) == [SHAPE]
    assert call("credentials", "inherit") == [SHAPE]
    assert call("credentials", {**APP, **SONAR, "SONAR_TOKEN": "${{ secrets.OTHER_TOKEN }}"}) == [SHAPE]
    assert call("toolchain", {**APP, **SONAR}) == [SHAPE]


@pytest.mark.feature("protected-execution-named-secrets")
def test_the_secret_catalogue_names_the_public_job_secrets_and_existing_apps() -> None:
    assert authority.SECRETS == frozenset(
        {
            "AGENTICORE_APP_ID",
            "AGENTICORE_APP_PRIVATE_KEY",
            "CF_ACCESS_CLIENT_ID",
            "CF_ACCESS_CLIENT_SECRET",
            "CHANGELOG_LITELLM_KEY",
            "DOCS_SANITY_KEYWORDS",
            "SONAR_HOST_URL",
            "SONAR_READ_TOKEN",
            "SONAR_TOKEN",
            "TCC_CI_APP_PRIVATE_KEY",
            "TCC_CI_CLIENT_ID",
        }
    )
    assert authority.APPS == {
        "TCC_CI_CLIENT_ID": "TCC_CI_APP_PRIVATE_KEY",
        "AGENTICORE_APP_ID": "AGENTICORE_APP_PRIVATE_KEY",
    }


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize("setting", ["ACCESS_KEY", "BUCKET", "ENDPOINT", "SECRET_KEY"])
def test_a_public_job_naming_a_lab_store_credential_is_refused(setting: str) -> None:
    secret = f"CI_LAB_FLAKES_{setting}"
    job = {
        "runs-on": "anton-oss-light",
        "permissions": {"contents": "read"},
        "steps": [{"run": "make", "env": {"KEY": "${{ secrets." + secret + " }}"}}],
    }
    assert report.coverage_problems(report.inventory({"tests.yml": {"jobs": {"flake-budget": job}}})) == [
        f"tests.yml/flake-budget: {secret} is outside the named secret catalogue"
    ]
    with pytest.raises(ValueError, match=secret):
        authority.Authority("read", frozenset({secret}))


def _lab_flake_job() -> dict[str, Any]:
    guard = (
        "github.event_name == 'workflow_dispatch'"
        " && github.repository == 'the-cloud-clockwork/agentihooks'"
        " && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
        ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor)'
        ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor)'
    )
    return {
        "runs-on": "anton-oss-light",
        "permissions": {"contents": "read"},
        "steps": [
            {
                "uses": "actions/checkout@v4",
                "with": {
                    "ref": "${{ github.ref == 'refs/heads/dev' && github.event.inputs.head || github.sha }}",
                    "persist-credentials": False,
                },
            },
            {
                "if": guard,
                "run": "agentihooks ci lab flakes",
                "env": {
                    "CI_LAB_MINIO_ACCESS_KEY": "${{ secrets.CI_LAB_FLAKES_ACCESS_KEY }}",
                    "CI_LAB_MINIO_SECRET_KEY": "${{ secrets.CI_LAB_FLAKES_SECRET_KEY }}",
                },
            },
        ],
    }


@pytest.mark.feature("flake-budget-job-wiring")
def test_only_the_default_branch_budget_export_owns_the_two_lab_keys() -> None:
    job = _lab_flake_job()
    assert report.OWN["test.yml/flake-budget"] == frozenset({"CI_LAB_FLAKES_ACCESS_KEY", "CI_LAB_FLAKES_SECRET_KEY"})
    assert report.coverage_problems(report.inventory({"test.yml": {"jobs": {"flake-budget": job}}})) == []


@pytest.mark.feature("lab-flakes-check-transport")
@pytest.mark.parametrize("change", ["none", "guard", "job", "scope", "checkout"])
def test_lab_check_app_token_scope_is_read_only_and_confined_to_the_trusted_budget(change: str) -> None:
    job = _lab_flake_job()
    mint: dict[str, Any] = {
        "id": "app-token",
        "if": authority.LAB_FLAKE_GUARD,
        "uses": "actions/create-github-app-token@v3.2.0",
        "with": {
            "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
            "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
            "permission-contents": "read",
            "permission-checks": "read",
        },
    }
    job["steps"].append(mint)
    name = "test.yml/flake-budget"
    if change == "guard":
        mint.pop("if")
    elif change == "job":
        name = "test.yml/other"
    elif change == "scope":
        mint["with"]["permission-actions"] = "read"
    elif change == "checkout":
        job["steps"][0]["with"]["ref"] = "untrusted"
    assert authority.APP_PROFILES["lab-flake-checks"] == {"contents": "read", "checks": "read"}
    problems = authority._job_problems(name, job, None, authority.SECRETS)
    assert any("App token" in problem for problem in problems) is (change != "none")


@pytest.mark.feature("flake-budget-job-wiring")
@pytest.mark.parametrize(
    "damage", ["workflow", "job", "event", "repository", "branch", "actor", "triggering_actor", "checkout", "job-env"]
)
def test_lab_keys_are_refused_outside_the_protected_budget_export(damage: str) -> None:
    job = _lab_flake_job()
    workflow, name = "test.yml", "flake-budget"
    if damage == "workflow":
        workflow = "other.yml"
    elif damage == "job":
        name = "other"
    elif damage == "checkout":
        job["steps"][0]["with"]["ref"] = "${{ inputs.head }}"
    elif damage == "job-env":
        job["env"] = job["steps"][1].pop("env")
    else:
        job["steps"][1]["if"] = job["steps"][1]["if"].replace(
            {
                "event": "github.event_name == 'workflow_dispatch'",
                "repository": "github.repository == 'the-cloud-clockwork/agentihooks'",
                "branch": "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)",
                "actor": "github.actor)",
                "triggering_actor": "github.triggering_actor)",
            }[damage],
            "true",
        )
    problems = report.coverage_problems(report.inventory({workflow: {"jobs": {name: job}}}))
    assert any("CI_LAB_FLAKES_ACCESS_KEY" in problem for problem in problems)
    assert any("CI_LAB_FLAKES_SECRET_KEY" in problem for problem in problems)


@pytest.mark.feature("protected-execution-named-secrets")
def test_the_trusted_guard_admits_only_home_lab_pools() -> None:
    pools = ["anton-oss", "anton-oss-light"]
    assert list(authority.ADMITTED_POOLS) == pools
    assert set(pools) == set(ci_runner_trust.CLASS_POOLS.values())
    assert ci_runner_trust.HOSTED not in authority.ADMITTED_POOLS
    listed = re.fullmatch(r"contains\(fromJSON\('(.*)'\), needs\.admission\.outputs\.runner\)", authority.TRUSTED)
    assert listed is not None
    assert json.loads(listed.group(1)) == pools
    assert authority.guard("${{ needs.admission.outputs.recipe == 'registry' }}") == (
        "${{ (needs.admission.outputs.recipe == 'registry') && " + authority.TRUSTED + " }}"
    )


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize(
    ("pools", "held"),
    [
        (["anton-oss", "anton-oss-light"], True),
        (["anton-oss", "anton-oss-batch", "anton-oss-light"], False),
        (["anton-oss", "anton-oss-batch"], False),
        (["anton-oss", "anton-oss-light", "ubuntu-latest"], False),
        (["anton-oss", "anton-oss-batch", "anton-oss-light", "anton-oss-queue"], False),
        (["anton-oss", "anton-oss-batch", "anton-oss-light", "ubuntu-latest"], False),
        (["anton-oss", "anton-oss-queue"], False),
        ([], False),
    ],
)
def test_a_secret_job_is_held_only_by_the_announced_or_the_installed_pool_list(pools: list[str], held: bool) -> None:
    contract = ci_executor.candidate_contract()
    listed = json.dumps(pools, separators=(",", ":"))
    trusted = f"contains(fromJSON('{listed}'), needs.admission.outputs.runner)"
    job = contract["jobs"]["execute_credentials"]
    job["if"] = job["if"].replace(authority.TRUSTED, trusted)
    assert trusted in job["if"]
    problem = "execute_credentials: secret or write authority runs only behind the trusted admission guard"
    assert authority.contract_problems(contract) == ([] if held else [problem])


@pytest.mark.feature("protected-execution-named-secrets")
def test_the_installed_and_candidate_contracts_hold_their_authority() -> None:
    assert authority.contract_problems(ci_runner_trust.executor_contract()) == []
    assert authority.contract_problems(ci_executor.candidate_contract()) == []


@pytest.mark.feature("protected-execution-named-secrets")
def test_candidate_recipes_carry_exactly_their_declared_authority() -> None:
    contract = ci_executor.candidate_contract()
    jobs = contract["jobs"]
    for name in ci_executor.RECIPE_NAMES:
        job = jobs["execute" if name == "command" else "execute_" + name]
        declared = ci_executor.recipe(name).authority
        assert job.get("permissions", {}) == declared.permissions
        assert authority.authority_of(job, None) == declared
    assert ci_executor.recipe("credentials").authority == authority.Authority("read", frozenset(SONAR))
    assert jobs["execute_credentials"]["if"] == (
        "${{ (needs.admission.outputs.recipe == 'credentials') && " + authority.TRUSTED + " }}"
    )
    assert jobs["execute_toolchain"]["if"] == "${{ needs.admission.outputs.recipe == 'toolchain' }}"
    assert contract["on"]["workflow_call"]["secrets"] == {
        name: {"required": False}
        for name in (
            *ci_runner_trust.EXECUTOR_SECRETS,
            *SONAR,
            *(secret for held in ci_executor.CARRIERS.values() for secret in held.secrets),
        )
    }
    assert jobs["execute_credentials"]["steps"][-1]["env"] == {"COMMAND": "${{ inputs.command }}", **SONAR}


@pytest.mark.feature("protected-execution-named-secrets")
def test_rendering_refuses_steps_that_exceed_their_recipe_authority() -> None:
    contract = installed()
    contract["jobs"]["execute"]["if"] = "${{ needs.admission.outputs.recipe == 'command' }}"
    contract["jobs"]["execute"]["steps"][2]["env"].update(SONAR)
    with pytest.raises(ValueError, match="execute: its steps hold other secrets than its recipe declares"):
        authority.authorized(deepcopy(contract), {"execute": authority.Authority()})
    held = authority.Authority("read", frozenset(SONAR))
    rendered = authority.authorized(contract, {"execute": held})
    assert rendered["jobs"]["execute"]["if"] == authority.guard("${{ needs.admission.outputs.recipe == 'command' }}")
    assert rendered["jobs"]["execute"]["permissions"] == {"contents": "read"}
    assert set(rendered["on"]["workflow_call"]["secrets"]) == {*ci_runner_trust.EXECUTOR_SECRETS, *SONAR}


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize(
    ("path", "value", "problem"),
    [
        (
            ("jobs", "admission", "outputs", "token"),
            "${{ steps.token.outputs.token }}",
            "admission: admission outputs only its decision and its selected recipe",
        ),
        (
            ("jobs", "admission", "outputs", "token"),
            "${{ steps.token.outputs.token }}",
            "admission: the admission token reaches only the admission decision",
        ),
        (
            ("jobs", "admission", "steps", 1, "with", "permission-contents"),
            "write",
            "admission: the admission token stays read only",
        ),
        (
            ("jobs", "admission", "steps", 2, "env", "KEY"),
            "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
            "admission: admission binds only the App pair to its token step",
        ),
        (
            ("jobs", "execute", "steps", 2, "env", "KEY"),
            "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
            "execute: secret or write authority runs only behind the trusted admission guard",
        ),
        (
            ("jobs", "execute", "steps", 2, "run"),
            'echo "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}"',
            "execute: secrets reach only a step env or input by exact reference at steps.2.run",
        ),
        (
            ("jobs", "execute", "env"),
            {"KEY": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}"},
            "execute: secrets reach only a step env or input by exact reference at env.KEY",
        ),
        (
            ("jobs", "execute", "steps", 2, "env", "ALL"),
            "${{ toJSON(secrets) }}",
            "execute: secrets reach only a step env or input by exact reference at steps.2.env.ALL",
        ),
        (
            ("env",),
            {"KEY": "${{ secrets.TCC_CI_CLIENT_ID }}"},
            "workflow: secrets reach only a step env or input by exact reference at env.KEY",
        ),
        (
            ("on", "workflow_call", "secrets", "OTHER_SECRET"),
            {"required": False},
            "workflow: OTHER_SECRET is outside the named secret catalogue",
        ),
        (("permissions",), "write-all", "workflow: the workflow token defaults to the read profile"),
        (
            ("jobs", "execute", "permissions"),
            {"actions": "write", "contents": "write", "packages": "write"},
            "execute: its permissions are not a protected profile",
        ),
        (("jobs", "execute", "permissions"), "write-all", "execute: its permissions are not a protected profile"),
        (
            ("jobs", "execute", "permissions"),
            {"contents": "read", "packages": "write"},
            "execute: secret or write authority runs only behind the trusted admission guard",
        ),
        (
            ("jobs", "nested"),
            {"uses": "./.github/workflows/other.yml", "secrets": "inherit"},
            "nested: protected execution makes no nested reusable call",
        ),
    ],
)
def test_execution_authority_plants_are_red(path: tuple[Any, ...], value: object, problem: str) -> None:
    contract = installed()
    node: Any = contract
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    assert problem in authority.contract_problems(contract)


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize(
    "job",
    [
        guarded({"contents": "read", "packages": "write"}, LOGIN),
        guarded(
            {"actions": "read", "contents": "read"},
            MINT,
            {"run": "gh api rate_limit", "env": {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"}},
        ),
        {
            **guarded({"contents": "read"}, {"run": "scan", "env": {"SONAR_TOKEN": "${{ secrets.SONAR_TOKEN }}"}}),
            "if": "${{ (needs.admission.outputs.recipe == 'scan') && " + authority.TRUSTED + " }}",
        },
        {
            "needs": "admission",
            "runs-on": ci_runner_trust.ADMITTED_RUNNER,
            "permissions": {"actions": "read", "contents": "read"},
            "steps": [{"run": "gh run list", "env": {"GH_TOKEN": "${{ github.token }}"}}],
        },
    ],
)
def test_allowed_execution_authority_passes(job: dict[str, Any]) -> None:
    assert authority.contract_problems(joined(job, "SONAR_TOKEN")) == []


@pytest.mark.feature("protected-execution-named-secrets")
@pytest.mark.parametrize(
    ("job", "problem"),
    [
        (
            {
                **guarded({"contents": "read", "packages": "write"}, LOGIN),
                "if": "${{ needs.admission.outputs.recipe == 'publish' || " + authority.TRUSTED + " }}",
            },
            GUARD,
        ),
        (
            {
                **guarded({"contents": "read", "packages": "write"}, LOGIN),
                "if": "${{ (inputs.a) || (inputs.b) && " + authority.TRUSTED + " }}",
            },
            GUARD,
        ),
        ({**guarded({"contents": "read", "packages": "write"}, LOGIN), "runs-on": "ubuntu-latest"}, GUARD),
        ({**guarded({"contents": "read", "packages": "write"}, LOGIN), "needs": "other"}, GUARD),
        (
            guarded({"contents": "read"}, {"run": "scan", "env": {"KEY": "${{ secrets.SONAR_READ_TOKEN }}"}}),
            "publish: SONAR_READ_TOKEN is not declared by the protected workflow",
        ),
        (
            guarded(
                {"actions": "read", "contents": "read"},
                {**MINT, "with": {key: value for key, value in MINT["with"].items() if key != "permission-actions"}},
            ),
            MINTED,
        ),
        (
            guarded(
                {"actions": "read", "contents": "read"},
                {**MINT, "with": {**MINT["with"], "private-key": "${{ secrets.AGENTICORE_APP_PRIVATE_KEY }}"}},
            ),
            MINTED,
        ),
        (
            guarded(
                {"actions": "read", "contents": "read"},
                {**MINT, "with": {**MINT["with"], "permission-actions": "admin"}},
            ),
            MINTED,
        ),
        (
            guarded(
                {"actions": "read", "contents": "read"},
                {**MINT, "with": {**MINT["with"], "permission-contents": "write", "permission-workflows": "write"}},
            ),
            MINTED,
        ),
        (
            guarded(
                {"actions": "read", "contents": "read"},
                {**MINT, "with": {**MINT["with"], "permission-actions": "write"}},
            ),
            MINTED,
        ),
        (
            guarded({"contents": "read"}, {"run": "echo ${{ SECRETS.TCC_CI_APP_PRIVATE_KEY }}"}),
            "publish: secrets reach only a step env or input by exact reference at steps.0.run",
        ),
    ],
)
def test_execution_authority_faults_are_red(job: dict[str, Any], problem: str) -> None:
    assert problem in authority.contract_problems(joined(job, "SONAR_TOKEN", "AGENTICORE_APP_PRIVATE_KEY"))


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_authority_report_counts_the_live_workflows(capsys: pytest.CaptureFixture[str]) -> None:
    assert report.main(["--root", str(ROOT)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(
        r"Execution authority: \d+ public jobs, \d+ beyond the read profile, \d+ with their own permissions, "
        r"\d+ profiles, \d+ secret consumers, \d+ named secrets, 0 problems",
        lines[0],
    )
    assert all(re.fullmatch(r"[a-z-]+: \d+ public jobs", line) for line in lines[1:])
    assert not any("${{" in line for line in lines)


@pytest.mark.feature("protected-execution-permission-profiles")
def test_the_authority_report_fails_on_an_unrepresented_job_or_executor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    job = {
        "runs-on": "anton-oss",
        "permissions": {"deployments": "write"},
        "steps": [{"run": "make", "env": {"KEY": "${{ secrets.SONAR_TOKEN }}"}}],
    }
    (folder / "deploy.yml").write_text(yaml.safe_dump({"jobs": {"ship": job}}))
    contract = installed()
    contract["jobs"]["execute"]["permissions"] = "write-all"
    (folder / ci_runner_trust.EXECUTOR_FILE).write_text(yaml.safe_dump(contract))
    (folder / "notes.txt").write_text("ignored")
    assert report.main(["--root", str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Execution authority: 2 public jobs, 1 beyond the read profile, 1 with their own permissions, 1 profiles, "
        "2 secret consumers, 3 named secrets, 3 problems",
        "read: 1 public jobs",
        "::error::deploy.yml/ship: its permissions have no protected profile",
        "::error::execute: its permissions are not a protected profile",
        "::error::execute: secret or write authority runs only behind the trusted admission guard",
    ]
