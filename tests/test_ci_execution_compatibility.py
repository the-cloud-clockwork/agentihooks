"""The caller compatibility report lists every workflow job and fails on any need no protected job carrier holds."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_executor, ci_runner_trust
from scripts.ci_executor import compatibility, report
from scripts.ci_executor.services import service

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
KNOWN_GAPS = {
    "access-audit.yml/audit: NTFY_WRITER_PASSWORD belongs to this job alone and has no carrier",
    "changelog.yml/explain: CHANGELOG_LITELLM_KEY belongs to this job alone and has no carrier",
    "feature-suite.yml/features: step Restore the service images saved on dev: "
    "a job composite cannot hold the deadline of actions/cache/restore@v4",
    "feature-suite.yml/features: step Save the service images for later runs: "
    "a job composite cannot hold the deadline of actions/cache/save@v4",
    "test.yml/unit-selected: step Wait for the early collection: "
    "a job composite cannot hold the deadline of .github/actions/await-download",
    "proofs.yml/mutation-plan: output docker is not one the executor returns",
    "ci-templates.yml/actionlint: step 1: action actions/setup-go@v5 has no carrier",
    "dev-push.yml/reserve: job key continue-on-error has no carrier",
    "dev-push.yml/short-set: output publish is not one the executor returns",
    "dev-short.yml/tests: step 1: action ./.github/jobs/proofs/focused-tests has no carrier",
    "proofs.yml/tests-leg: step 1: action ./.github/jobs/proofs/focused-tests has no carrier",
    "executor-recipes-proof.yml/admission: output repository is not one the executor returns",
    "executor-recipes-proof.yml/composites: step 4: action ./source/tests/fixtures/ci_executor/local has no carrier",
    "executor-recipes-proof.yml/composites: step 5: action ./protected/tests/fixtures/ci_executor/local has no carrier",
    "pages.yml/build: step Build with Jekyll: action actions/jekyll-build-pages@v1 has no carrier",
    "pages.yml/build: step Upload artifact: action actions/upload-pages-artifact@v3 has no carrier",
    "pages.yml/deploy: job key environment has no carrier",
    "pages.yml/deploy: step Setup Pages: action actions/configure-pages@v5 has no carrier",
    "pages.yml/deploy: step Deploy to GitHub Pages: action actions/deploy-pages@v4 has no carrier",
    "promote.yml/promote: job key environment has no carrier",
    "swarm-dev-images.yml/batch: minutes: Recipe budgets must be integer minutes from 1 through 120",
}
LIGHT = "${{ trusted && 'anton-oss-light' || 'ubuntu-latest' }}"
QUEUED = "${{ trusted && (queued && 'anton-oss-queue' || 'anton-oss') || 'ubuntu-latest' }}"
COMPOSITES = frozenset({".github/actions/setup-uv", ".github/actions/nats-server", ".github/actions/await-download"})
STEP: dict[str, Any] = {"name": "Build", "run": "make"}
JOB: dict[str, Any] = {"runs-on": LIGHT, "timeout-minutes": 5, "steps": [STEP]}
ACTION: dict[str, Any] = {
    "inputs": {"context": {"required": True}},
    "runs": {"using": "composite", "steps": [{"run": "make", "shell": "bash -e {0}"}]},
}


def grade(job: dict[str, Any], action: dict[str, Any] | None = None, **workflow: Any) -> compatibility.Requirement:
    parent = {"permissions": {"contents": "read"}, "jobs": {"build": job}} | workflow
    tree = compatibility.Tree({"a.yml": parent}, {"a/build": ACTION if action is None else action}, COMPOSITES)
    (found,) = compatibility.requirements(tree)
    assert found.job == "a.yml/build"
    return found


def call(recipe: str = "job", command: str = '{"job": "a/build", "minutes": 5}', **job: Any) -> dict[str, Any]:
    names = (*ci_runner_trust.EXECUTOR_SECRETS, *sorted(ci_executor.recipe(recipe).authority.secrets))
    return {
        "uses": ci_runner_trust.EXECUTOR_CALL,
        "with": {"pool": "standard", "recipe": recipe, "command": command},
        "secrets": {name: "${{ secrets." + name + " }}" for name in names},
    } | job


def step(**keys: Any) -> dict[str, Any]:
    return JOB | {"steps": [{"name": "Build", **keys}]}


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_the_live_report_lists_every_job_and_only_the_known_gaps() -> None:
    tree = compatibility.read(ROOT)
    found = compatibility.requirements(tree)
    jobs = {
        f"{path.name}/{name}": job
        for path in (ROOT / ".github/workflows").iterdir()
        if path.suffix in (".yml", ".yaml")
        for name, job in yaml.safe_load(path.read_text())["jobs"].items()
    }
    assert [entry.job for entry in found] == sorted(jobs, key=lambda key: tuple(key.split("/")))
    public = {
        key
        for key, job in jobs.items()
        if "anton-oss" in json.dumps(job.get("runs-on"), default=str)
        and not key.startswith(f"{ci_runner_trust.EXECUTOR_FILE}/")
    }
    assert {entry.job for entry in found if entry.kind == "direct"} == public
    behind = {key for key, job in jobs.items() if job.get("uses") == ci_runner_trust.EXECUTOR_CALL}
    assert {entry.job for entry in found if entry.kind == "carried"} == behind
    for entry in found:
        if entry.kind in ("carried", "direct"):
            assert entry.recipe in ci_executor.CARRIERS and entry.pool in ci_runner_trust.CLASS_POOLS, entry.job
    assert {f"{entry.job}: {problem}" for entry in found for problem in entry.problems} == KNOWN_GAPS


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_direct_job_is_listed_with_everything_a_carrier_must_hold() -> None:
    job = {
        "name": "Build",
        "if": "always()",
        "needs": ["plan"],
        "runs-on": QUEUED,
        "permissions": {"actions": "read", "contents": "read"},
        "timeout-minutes": 25,
        "env": {"KEY": "value"},
        "outputs": {"shards": "${{ steps.x.outputs.shards }}", "count": "1"},
        "steps": [
            {"uses": "actions/checkout@v4", "with": {"path": "head", "token": "${{ secrets.GITHUB_TOKEN }}"}},
            {"uses": "./head/.github/actions/setup-uv"},
            {"run": "make", "env": {"ID": "${{ secrets.TCC_CI_CLIENT_ID }}"}, "timeout-minutes": 3},
        ],
    }
    assert grade(job) == compatibility.Requirement(
        job="a.yml/build",
        kind="direct",
        recipe="job_apps",
        pool="standard",
        profile="read-actions",
        secrets=("TCC_CI_CLIENT_ID",),
        minutes="25",
        outputs=("count", "shards"),
        actions=(".github/actions/setup-uv", "actions/checkout@v4"),
    )


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize(
    ("runs_on", "pool", "problems"),
    [
        (
            "${{ needs.mutation-plan.outputs.docker == 'true' && 'anton-oss' || 'anton-oss-batch' }}",
            "batch",
            (),
        ),
        (
            "${{ needs.mutation-plan.outputs.docker == 'true' && 'anton-oss' || 'anton-oss-light' }}",
            None,
            ("its runner is not one class pool",),
        ),
    ],
)
def test_the_docker_pool_pair_resolves_and_an_unrelated_pair_does_not(
    runs_on: str, pool: str | None, problems: tuple[str, ...]
) -> None:
    found = grade(JOB | {"runs-on": runs_on})
    assert (found.pool, found.problems) == (pool, problems)


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize(
    ("needs", "recipe"),
    [
        ({}, "job"),
        ({"services": {"redis": service("redis").rendered()}}, "job_services"),
        ({"env": {"KEY": "${{ secrets.DOCS_SANITY_KEYWORDS }}"}}, "job_docs"),
        ({"env": {"KEY": "${{ secrets.AGENTICORE_APP_ID }}"}}, "job_agenticore"),
        ({"env": {"KEY": "${{ secrets.SONAR_TOKEN }}"}}, "job_sonar"),
    ],
)
def test_the_named_recipe_is_the_smallest_carrier_that_holds_the_job(needs: dict[str, Any], recipe: str) -> None:
    found = grade(JOB | needs)
    assert (found.recipe, found.problems) == (recipe, ())


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize(
    ("job", "problem"),
    [
        (JOB | {"runs-on": ["anton-oss", "anton-oss-batch"]}, "its runner is not one class pool"),
        (JOB | {"runs-on": "anton-oss-huge"}, "its runner is not one class pool"),
        (JOB | {"runs-on": "anton-oss-light2"}, "its runner is not one class pool"),
        (JOB | {"runs-on": "anton-oss-light_x"}, "its runner is not one class pool"),
        (step(uses="./head/.github/actions/setup-uv"), "step Build: no earlier step checks out head"),
        (JOB | {"timeout-minutes": 121}, "minutes: Recipe budgets must be integer minutes from 1 through 120"),
        (
            JOB | {"timeout-minutes": "${{ inputs.minutes }}"},
            "minutes: Timeout must be a bounded integer or a protected event budget",
        ),
        (JOB | {"container": "python:3.12"}, "job key container has no carrier"),
        (JOB | {"continue-on-error": True}, "job key continue-on-error has no carrier"),
        (JOB | {"outputs": {"wheel": "x"}}, "output wheel is not one the executor returns"),
        (JOB | {"env": {"KEY": "${{ secrets.UNKNOWN }}"}}, "no job carrier holds UNKNOWN"),
        (
            JOB | {"env": {"KEY": "${{ secrets.SONAR_TOKEN }}"}, "services": {"redis": service("redis").rendered()}},
            "no job carrier holds SONAR_TOKEN, redis",
        ),
        (JOB | {"services": {"redis": {"image": "redis:8"}}}, "service redis is not a carried shape"),
        (step(run="make", shell="python"), "step Build: shell python has no carrier"),
        (step(run="make", background=True), "step Build: step key background has no carrier"),
        (step(uses="actions/stale@v9"), "step Build: action actions/stale@v9 has no carrier"),
        (step(uses="./.github/actions/gone"), "step Build: action .github/actions/gone has no carrier"),
        (
            step(**{"uses": "./.github/actions/await-download", "timeout-minutes": 4}),
            "step Build: a job composite cannot hold the deadline of .github/actions/await-download",
        ),
        (
            step(**{"run": "make", "timeout-minutes": 0}),
            "step Build: Recipe budgets must be integer minutes from 1 through 120",
        ),
    ],
)
def test_a_need_no_carrier_holds_is_named(job: dict[str, Any], problem: str) -> None:
    assert grade(job).problems == (problem,)


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_secret_one_job_owns_is_a_gap_of_that_job_beside_its_carrier(monkeypatch: pytest.MonkeyPatch) -> None:
    job = JOB | {"env": {"ID": "${{ secrets.TCC_CI_CLIENT_ID }}", "KEY": "${{ secrets.LOGIN }}"}}
    monkeypatch.setitem(report.OWN, "a.yml/build", frozenset({"LOGIN"}))
    owner = grade(job)
    assert (owner.recipe, owner.secrets) == ("job_apps", ("LOGIN", "TCC_CI_CLIENT_ID"))
    assert owner.problems == ("LOGIN belongs to this job alone and has no carrier",)
    monkeypatch.delitem(report.OWN, "a.yml/build")
    monkeypatch.setitem(report.OWN, "b.yml/build", frozenset({"LOGIN"}))
    assert grade(job).problems == ("no job carrier holds LOGIN, TCC_CI_CLIENT_ID",)


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_service_no_carrier_starts_is_named_twice() -> None:
    assert grade(JOB | {"services": {"mysql": {"image": "mysql:9"}}}).problems == (
        "no job carrier holds mysql",
        "service mysql is not a carried shape",
    )


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_job_outside_the_profiles_or_without_contents_read_is_named() -> None:
    unprofiled = "its permissions have no protected profile"
    assert grade(JOB | {"permissions": {"contents": "read", "deployments": "write"}}).problems == (unprofiled,)
    assert grade(JOB | {"permissions": {"actions": "write"}}).problems == (
        "its permissions do not grant the executor contents read",
    )
    assert grade(JOB, permissions=None).problems == (unprofiled,)
    assert grade(JOB, defaults={"run": {"shell": "bash"}}).problems == (
        "workflow defaults do not reach a job composite",
    )


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize("uses", [None, "actions/github-script@v7", "./.github/actions/nats-server"])
def test_a_deadline_a_script_or_a_self_bounded_composite_enforces_is_held(uses: str | None) -> None:
    body = {"run": "make"} if uses is None else {"uses": uses}
    assert grade(step(**body, **{"timeout-minutes": 3})).problems == ()


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_carried_job_is_listed_from_its_composite() -> None:
    action = ACTION | {
        "inputs": {"context": {}, "DOCS_SANITY_KEYWORDS": {}},
        "outputs": {"scope": {}, "matrix": {}},
        "runs": {"steps": [{"uses": "./.github/actions/setup-uv"}, {"run": "make", "shell": "bash"}]},
    }
    command = '{"job": "a/build", "minutes": 7, "base": ${{ toJSON(needs.base.outputs.base) }}}'
    assert grade(call("job_docs", command), action) == compatibility.Requirement(
        job="a.yml/build",
        kind="carried",
        recipe="job_docs",
        pool="standard",
        profile="read",
        secrets=("DOCS_SANITY_KEYWORDS",),
        minutes="7",
        outputs=("matrix", "scope"),
        actions=(".github/actions/setup-uv",),
    )
    assert grade(call("job_services")).services == ("otel-collector", "pgvector", "redis")


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize(
    ("job", "action", "problem"),
    [
        (call(secrets={}), {}, "its executor call does not match a recipe's inputs and secrets"),
        (call(uses=ci_runner_trust.EXECUTOR), {}, "its executor call does not match a recipe's inputs and secrets"),
        (call(command='{"job": "a/gone", "minutes": 5}'), {}, "its context names no job composite"),
        (call(command='{"job": "a/build", "minutes": 121}'), {}, "minutes: a carried job runs from 1 to 120"),
        (call(command='{"job": "a/build"}'), {}, "minutes: a carried job runs from 1 to 120"),
        (call(permissions={"deployments": "write"}), {}, "its permissions have no protected profile"),
        (call(), {"inputs": {"context": {}, "SONAR_TOKEN": {}}}, "job does not hold SONAR_TOKEN"),
        (call(), {"outputs": {"wheel": {}}}, "output wheel is not one the executor returns"),
        (
            call(),
            {"runs": {"steps": [{"run": "make", "shell": "bash", "timeout-minutes": 3}]}},
            "step 0: step key timeout-minutes has no carrier",
        ),
        (
            call(),
            {"runs": {"steps": [{"id": "old", "uses": "actions/stale@v9"}]}},
            "step old: action actions/stale@v9 has no carrier",
        ),
    ],
)
def test_a_carried_job_beyond_its_carrier_is_named(job: dict[str, Any], action: dict[str, Any], problem: str) -> None:
    found = grade(job, ACTION | action)
    assert (found.kind, found.problems) == ("carried", (problem,))


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_context_that_is_not_json_names_no_composite() -> None:
    assert grade(call(command="make")).problems == (
        "its context names no job composite",
        "minutes: a carried job runs from 1 to 120",
    )


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_call_of_a_native_recipe_is_listed_without_a_composite() -> None:
    assert grade(call("toolchain", "make")) == compatibility.Requirement(
        "a.yml/build", "carried", "toolchain", "standard", "read"
    )


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize(
    ("job", "kind", "problems"),
    [
        ({"runs-on": "ubuntu-latest"}, "hosted", ()),
        (
            {"runs-on": ci_runner_trust.ADMITTED_RUNNER},
            "unresolved",
            (f"the report cannot read where {ci_runner_trust.ADMITTED_RUNNER} runs",),
        ),
        ({"uses": "./.github/workflows/a.yml"}, "nested", ()),
        ({"uses": "./.github/workflows/b.yml"}, "nested", ("./.github/workflows/b.yml is not in the tree",)),
        (
            {"runs-on": "${{ matrix.runner }}"},
            "unresolved",
            ("the report cannot read where ${{ matrix.runner }} runs",),
        ),
        (
            {"uses": "o/r/.github/workflows/x.yml@v1"},
            "unresolved",
            ("the report cannot read where o/r/.github/workflows/x.yml@v1 runs",),
        ),
        ({}, "unresolved", ("the report cannot read where None runs",)),
    ],
)
def test_no_job_is_left_out_and_an_unknown_runner_is_a_problem(
    job: dict[str, Any], kind: compatibility.Kind, problems: tuple[str, ...]
) -> None:
    assert grade(job) == compatibility.Requirement("a.yml/build", kind, problems=problems)


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_only_the_installed_executor_holds_admitted_jobs() -> None:
    contract = ci_executor.candidate_contract()
    found = compatibility.requirements(compatibility.Tree({"protected-execution.yml": contract}, {}, COMPOSITES))
    kinds = {entry.job.partition("/")[2]: (entry.kind, entry.problems) for entry in found}
    assert kinds == {name: ("admitted", ()) for name in contract["jobs"]}


@pytest.mark.feature("protected-execution-caller-compatibility")
@pytest.mark.parametrize("workflow", [{}, {"jobs": None}, {"jobs": ["build"]}])
def test_a_workflow_whose_jobs_cannot_be_read_is_a_problem(workflow: dict[str, Any]) -> None:
    found = compatibility.requirements(compatibility.Tree({"a.yml": workflow}, {}, COMPOSITES))
    assert found == [compatibility.Requirement("a.yml", "unresolved", problems=("the report cannot read its jobs",))]


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_carried_job_without_minutes_records_none() -> None:
    assert grade(call(command='{"job": "a/build"}')).minutes is None


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_the_command_prints_lines_or_records_and_fails_on_a_gap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("ignored")
    local = tmp_path / ".github/actions/setup-uv/action.yml"
    local.parent.mkdir(parents=True)
    local.write_text("name: uv")
    jobs = {"build": step(uses="./.github/actions/setup-uv"), "plan": {"runs-on": "ubuntu-latest"}}
    (folder / "b.yml").write_text(yaml.safe_dump({"permissions": {"contents": "read"}, "jobs": jobs}))
    assert compatibility.main(["--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "Caller compatibility: 2 jobs, 0 unsupported features",
        "direct: 1 jobs",
        "hosted: 1 jobs",
    ]
    (folder / "a.yaml").write_text(yaml.safe_dump({"jobs": {"ship": {"runs-on": "self-hosted"}}}))
    assert compatibility.main(["--root", str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Caller compatibility: 3 jobs, 1 unsupported features",
        "direct: 1 jobs",
        "hosted: 1 jobs",
        "unresolved: 1 jobs",
        "::error::a.yaml/ship: the report cannot read where self-hosted runs",
    ]
    assert compatibility.main(["--root", str(tmp_path), "--json"]) == 1
    records = json.loads(capsys.readouterr().out)
    assert [record["job"] for record in records] == ["a.yaml/ship", "b.yml/build", "b.yml/plan"]
    assert records[1] == {
        "job": "b.yml/build",
        "kind": "direct",
        "recipe": "job",
        "pool": "light",
        "profile": "read",
        "secrets": [],
        "services": [],
        "minutes": "5",
        "outputs": [],
        "actions": [".github/actions/setup-uv"],
        "problems": [],
    }


@pytest.mark.feature("protected-execution-caller-compatibility")
def test_a_step_without_a_name_is_named_by_its_id_or_position() -> None:
    steps = [{"run": "make"}, {"id": "ship", "uses": "a/b@v1"}, {"uses": "c/d@v1"}]
    assert grade(JOB | {"steps": steps}) == replace(
        grade(JOB),
        actions=("a/b@v1", "c/d@v1"),
        problems=("step ship: action a/b@v1 has no carrier", "step 2: action c/d@v1 has no carrier"),
    )
