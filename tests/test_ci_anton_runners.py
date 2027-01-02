import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_executor import CARRIERS, is_candidate
from scripts.ci_runner_trust import ADMITTED_RUNNER, CLASS_POOLS, EXECUTOR_CALL, EXECUTOR_FILE
from tests.carried_jobs import context
from tests.helpers.workflow_yaml import load_yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

TRUSTED = (
    "(github.event_name != 'pull_request_target'"
    " && (github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)"
    ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.actor)'
    ' && contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor)'
    " || (github.event_name == 'merge_group' || github.event_name == 'push' && github.ref == 'refs/heads/dev')"
    " && github.actor == 'github-merge-queue[bot]' && (github.triggering_actor == 'github-merge-queue[bot]'"
    ' || contains(fromJSON(\'["nestorcolt","agenticore-app[bot]","tcc-main-ci[bot]"]\'), github.triggering_actor)))'
)


LIGHT, STANDARD = "anton-oss-light", "anton-oss"


def pool(label):
    return "${{ " + TRUSTED + f" && '{label}' || 'ubuntu-latest' }}}}"


MOVED = {
    ("proofs.yml", "landing"): LIGHT,
    ("proofs.yml", "gate-wait"): LIGHT,
    ("proofs.yml", "landing-tests"): STANDARD,
    ("proofs.yml", "landing-session-tests"): STANDARD,
    ("proofs.yml", "disclosure-baseline"): LIGHT,
    ("proofs.yml", "lab-memory-replay"): LIGHT,
    (EXECUTOR_FILE, "admission"): LIGHT,
    ("pages.yml", "build"): STANDARD,
    ("pages.yml", "deploy"): LIGHT,
    ("publish-pypi.yml", "verify"): LIGHT,
    ("ci-charts.yml", "publish"): LIGHT,
    ("ci-docker-image.yml", "image"): STANDARD,
    ("ci-templates.yml", "actionlint"): LIGHT,
    ("dev-push.yml", "gate"): LIGHT,
    ("dev-push.yml", "reserve"): LIGHT,
    ("dev-push.yml", "short-set"): LIGHT,
    ("dev-short.yml", "base"): LIGHT,
    ("executor-recipes-proof.yml", "admission"): LIGHT,
    ("executor-recipes-proof.yml", "comparison"): LIGHT,
    ("executor-recipes-proof.yml", "composites"): LIGHT,
    ("executor-recipes-proof.yml", "toolchain"): STANDARD,
    ("github-access-audit.yml", "read-back"): LIGHT,
    ("lost-runner.yml", "watch"): LIGHT,
    ("promote.yml", "promote"): LIGHT,
    ("protected-execution-proof.yml", "verify"): LIGHT,
    ("swarm-dev-images.yml", "batch"): LIGHT,
    ("test.yml", "promote"): LIGHT,
    ("test.yml", "promotion-ready"): LIGHT,
    ("proofs.yml", "lab-plants"): LIGHT,
    ("proofs.yml", "lab-plants-plan"): LIGHT,
    ("proofs.yml", "queue-evidence"): LIGHT,
    ("proofs.yml", "queue-evidence-verify"): LIGHT,
    ("changelog.yml", "changelog"): LIGHT,
    ("changelog.yml", "explain"): LIGHT,
    ("chaos.yml", "chaos"): STANDARD,
    ("chaos.yml", "restore"): STANDARD,
    ("ci-lab-image.yml", "image"): STANDARD,
    ("ci-lab-image.yml", "refresh"): LIGHT,
    ("proofs.yml", "mutation"): STANDARD,
    ("proofs.yml", "mutation-stats"): STANDARD,
    ("proofs.yml", "gate-mutation"): LIGHT,
    ("proofs.yml", "gate-mutation-stats"): STANDARD,
    ("proofs.yml", "mutation-plan"): STANDARD,
    ("proofs.yml", "mutation-probe"): STANDARD,
    ("proofs.yml", "mutation-refine"): LIGHT,
    ("proofs.yml", "mutation-replan"): LIGHT,
    ("proofs.yml", "mutation-shard"): STANDARD,
    ("proofs.yml", "mutation-stats-seed"): LIGHT,
    ("test.yml", "docs"): STANDARD,
    ("access-audit.yml", "audit"): LIGHT,
    ("branch-lanes.yml", "grade"): LIGHT,
    ("hive-worker.yml", "contracts"): LIGHT,
    ("hive-worker.yml", "kind"): STANDARD,
    ("brain-smoke.yml", "smoke"): STANDARD,
    ("codex-cache.yml", "seed"): STANDARD,
    ("release-equivalence.yml", "compare"): STANDARD,
    ("tick-equivalence.yml", "tick-equivalence"): STANDARD,
    ("helm-kind.yml", "kind"): STANDARD,
    ("hierarchy-cpu.yml", "grade"): LIGHT,
    ("hierarchy-cpu.yml", "hierarchy"): STANDARD,
    ("hierarchy-cpu.yml", "input-key"): LIGHT,
    ("hierarchy-cpu.yml", "load"): STANDARD,
    ("test.yml", "power-cut"): STANDARD,
    ("test.yml", "power-cut-whole"): STANDARD,
    ("test.yml", "tick-scale"): STANDARD,
    ("ledger-load.yml", "compare"): STANDARD,
    ("ledger-load.yml", "compare-grade"): LIGHT,
    ("ledger-load.yml", "load"): STANDARD,
    ("proofs.yml", "coverage-loss-plan"): LIGHT,
    ("proofs.yml", "coverage-loss-head"): STANDARD,
    ("proofs.yml", "coverage-loss-docker"): STANDARD,
    ("proofs.yml", "coverage-loss-report"): STANDARD,
    ("proofs.yml", "operations-cpu"): STANDARD,
    ("proofs.yml", "operations-receipts"): STANDARD,
    ("proofs.yml", "tests"): LIGHT,
    ("proofs.yml", "tests-docker"): STANDARD,
    ("proofs.yml", "tests-leg"): STANDARD,
    ("proofs.yml", "tests-one"): STANDARD,
    ("proofs.yml", "tests-plan"): LIGHT,
    ("proofs.yml", "branch-type-gate"): STANDARD,
    ("proofs.yml", "branch-dead-code"): LIGHT,
    ("proofs.yml", "branch-own-rules"): LIGHT,
    ("proofs.yml", "outage-patterns"): STANDARD,
    ("semgrep.yml", "charts"): LIGHT,
    ("semgrep.yml", "feature-tests"): LIGHT,
    ("semgrep.yml", "gates"): STANDARD,
    ("semgrep.yml", "gates-again"): STANDARD,
    ("semgrep.yml", "scan"): STANDARD,
    ("semgrep.yml", "scan-again"): STANDARD,
    ("dev-short.yml", "docs"): STANDARD,
    ("dev-push.yml", "hive-worker-contracts"): LIGHT,
    ("dev-push.yml", "hive-worker-image"): STANDARD,
    ("dev-short.yml", "lint"): LIGHT,
    ("dev-short.yml", "private-words"): LIGHT,
    ("dev-short.yml", "select"): STANDARD,
    ("dev-push.yml", "swarm-image"): STANDARD,
    ("dev-short.yml", "tests"): STANDARD,
    ("dev-short.yml", "tick-pattern-tree"): LIGHT,
    ("dev-short.yml", "type-gate-tree"): STANDARD,
    ("dev-push.yml", "worker-image"): STANDARD,
    ("startup-stages.yml", "measure"): STANDARD,
    ("swarm-image.yml", "publish"): STANDARD,
    ("swarm-image.yml", "release"): LIGHT,
    ("swarm-node-base.yml", "copy"): STANDARD,
    ("swarm-node-image.yml", "image"): STANDARD,
    ("swarm-node-image.yml", "release"): LIGHT,
    ("swarm-node-image.yml", "hive"): STANDARD,
    ("swarm-node-smoke.yml", "worker-health"): STANDARD,
    ("swarm-node-smoke.yml", "worker-image"): STANDARD,
    ("swarm-node-smoke.yml", "worker-image-compare"): LIGHT,
    ("swarm-smoke.yml", "compose-hive"): STANDARD,
    ("swarm-smoke.yml", "hive-join"): STANDARD,
    ("swarm-smoke.yml", "hive-launch"): STANDARD,
    ("swarm-smoke.yml", "smoke"): STANDARD,
    ("swarm-smoke.yml", "terminal-clients"): STANDARD,
    ("test-leaks.yml", "followup"): LIGHT,
    ("test-leaks.yml", "one-process"): STANDARD,
    ("test.yml", "admission"): LIGHT,
    ("test.yml", "queue-order"): LIGHT,
    ("test.yml", "collect"): STANDARD,
    ("test.yml", "coverage-baseline"): LIGHT,
    ("test.yml", "coverage-ratchet"): LIGHT,
    ("test.yml", "flake-budget"): LIGHT,
    ("test.yml", "gate-required"): LIGHT,
    ("test.yml", "kind-due"): STANDARD,
    ("test.yml", "lint"): STANDARD,
    ("test.yml", "lint-actions"): STANDARD,
    ("test.yml", "mutation-start"): LIGHT,
    ("test.yml", "queue-fail-fast"): LIGHT,
    ("test.yml", "refresh-durations"): STANDARD,
    ("count-record.yml" if (WORKFLOWS / "count-record.yml").exists() else "test.yml", "count-record"): STANDARD,
    ("test.yml", "reuse"): LIGHT,
    ("test.yml", "type-gate"): STANDARD,
    ("test.yml", "type-gate-tree"): STANDARD,
    ("test.yml", "select"): LIGHT,
    ("test.yml", "lab-authority"): LIGHT,
    ("test.yml", "lab-verdict"): LIGHT,
    ("test.yml", "shard-check"): LIGHT,
    ("test.yml", "sonar"): STANDARD,
    ("test.yml", "sonar-after-unit"): STANDARD,
    ("test.yml", "dep-manifest"): STANDARD,
    ("test.yml", "split"): STANDARD,
    ("test.yml", "stage-budget"): LIGHT,
    ("test.yml", "test-count"): STANDARD,
    ("test.yml", "test-summary"): LIGHT,
    ("test.yml", "tick-pattern-tree"): LIGHT,
    ("test.yml", "unit"): STANDARD,
    ("test.yml", "unit-lost"): LIGHT,
    ("test.yml", "unit-rerun"): STANDARD,
    ("writer-lock.yml", "inputs"): LIGHT,
    ("vm-release.yml", "raise"): LIGHT,
    ("writer-lock.yml", "scenario"): STANDARD,
    ("feature-suite.yml", "features"): STANDARD,
    ("worker-resources.yml", "measure"): STANDARD,
}
if (WORKFLOWS / "image-cleanup.yml").exists():
    MOVED[("image-cleanup.yml", "clean")] = LIGHT
if (WORKFLOWS / "actions-storage.yml").exists():
    MOVED[("actions-storage.yml", "prune")] = LIGHT
if (WORKFLOWS / "lab-check.yml").exists():
    MOVED[("lab-check.yml", "post")] = LIGHT
MOVED[("runner-reachability.yml", "standard")] = STANDARD
MOVED[("runner-reachability.yml", "light")] = LIGHT

if (WORKFLOWS / "events-smoke.yml").exists():
    MOVED[("events-smoke.yml", "smoke")] = STANDARD

OIDC = {("publish-pypi.yml", "publish")}

# The runner trust loader contract fixes this job's runner.
PROTECTED = {("runner-trust.yml", "actors")}

TARGET = {("gate-protected.yml", "grade"), ("gate-required.yml", "report"), ("queue-retry.yml", "retry")}

CLASSED = {
    ("lab-sandbox.yml", "lab-sandbox"),
    ("proofs.yml", "planner-sandbox"),
    ("protected-execution-fixture.yml", "admission"),
    ("protected-execution-fixture.yml", "execute"),
    ("protected-execution-fixture.yml", "execute_toolchain"),
    ("protected-execution-fixture.yml", "execute_comparison"),
    ("protected-execution-fixture.yml", "execute_composites"),
    ("protected-execution-fixture.yml", "execute_state"),
    ("protected-execution-fixture.yml", "execute_transfers"),
    ("protected-execution-fixture.yml", "execute_services"),
    ("protected-execution-fixture.yml", "execute_credentials"),
    ("protected-execution-fixture.yml", "execute_long"),
    ("protected-execution-fixture.yml", "execute_coverage"),
    ("protected-execution-fixture.yml", "execute_queue_check"),
    *(("protected-execution-fixture.yml", "execute_" + carrier) for carrier in CARRIERS),
}

HOSTED = OIDC | PROTECTED | TARGET | CLASSED
CONSOLIDATED = {
    ("test.yml", "durations"),
    ("swarm-node-smoke.yml", "worker-health"),
    ("swarm-smoke.yml", "compose-hive"),
    ("swarm-smoke.yml", "hive-join"),
    ("swarm-smoke.yml", "hive-launch"),
    ("swarm-smoke.yml", "terminal-clients"),
}


@cache
def workflows() -> dict[str, Any]:
    """Every workflow of the checkout by file name, read once for all tests here, which only read it."""
    return {path.name: load_yaml(path) for path in sorted(WORKFLOWS.glob("*.yml"))}


if "install-smoke" in workflows()["test.yml"]["jobs"]:
    MOVED[("test.yml", "install-smoke")] = LIGHT


ADMITTED = {
    (name, job)
    for name, workflow in workflows().items()
    if name == EXECUTOR_FILE and is_candidate(workflow)
    for job, spec in workflow["jobs"].items()
    if spec["runs-on"] == ADMITTED_RUNNER
}


def runner_jobs():
    return {
        (name, job): spec
        for name, workflow in workflows().items()
        for job, spec in workflow["jobs"].items()
        if "uses" not in spec and (name, job) not in ADMITTED
    }


class Null:
    def __getattr__(self, _):
        return self

    def __eq__(self, other):
        return other is None or isinstance(other, Null)

    def __hash__(self):
        return 0


class Context:
    def __init__(self, values):
        self.values = values

    def __getattr__(self, name):
        value = self.values.get(name, Null())
        return Context(value) if isinstance(value, dict) else value


def resolve(runs_on, needs=None, **github):
    body = re.fullmatch(r"\$\{\{(.*)\}\}", runs_on, re.S)
    if body is None:
        return runs_on
    expression = body.group(1).replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression)
    expression = re.sub(
        r"needs\.([\w-]+)\.outputs\.([\w-]+)", lambda m: repr((needs or {}).get(f"{m[1]}.{m[2]}", "")), expression
    )
    names = {
        "github": Context(github),
        "fromJSON": json.loads,
        "contains": lambda items, item: item in items,
        "startsWith": lambda text, prefix: str(text).lower().startswith(prefix.lower()),
    }
    return eval(expression, {"__builtins__": {}}, names)


def event(name, actor="nestorcolt", triggering=None, head="the-cloud-clockwork/agentihooks", ref="refs/heads/topic"):
    github = {
        "event_name": name,
        "actor": actor,
        "triggering_actor": triggering or actor,
        "repository": "the-cloud-clockwork/agentihooks",
        "ref": ref,
    }
    if name.startswith("pull_request"):
        github["event"] = {"pull_request": {"head": {"repo": {"full_name": head}}}}
    return github


TRUSTED_EVENTS = [
    event("push"),
    event("pull_request"),
    event("workflow_dispatch"),
    event("schedule"),
    event("pull_request", actor="agenticore-app[bot]"),
    event("merge_group", actor="github-merge-queue[bot]"),
    event("push", actor="github-merge-queue[bot]", ref="refs/heads/dev"),
]

UNTRUSTED_EVENTS = [
    event("pull_request", actor="stranger"),
    event("pull_request", head="stranger/agentihooks"),
    event("pull_request_target"),
    event("pull_request_target", actor="stranger"),
    event("pull_request_target", triggering="stranger"),
    event("pull_request_target", head="stranger/agentihooks"),
    event("pull_request_target", head=None),
    event("push", actor="github-merge-queue[bot]"),
    event("push", actor="github-merge-queue[bot]", triggering="nestorcolt"),
    event("workflow_dispatch", actor="github-merge-queue[bot]", triggering="nestorcolt", ref="refs/heads/dev"),
    event("workflow_dispatch", actor="nestorcolt", triggering="stranger"),
]


@pytest.mark.parametrize(
    ("workflow", "job"),
    sorted(
        (workflow, job)
        for workflow, job in MOVED
        if (workflow, job) not in CONSOLIDATED or job in workflows()[workflow]["jobs"]
    ),
)
def test_each_job_runs_on_its_isolated_anton_pool_only_for_trusted_actors(workflow: str, job: str) -> None:
    spec = workflows()[workflow]["jobs"][job]
    if spec.get("uses") == EXECUTOR_CALL:
        assert CLASS_POOLS[spec["with"]["pool"]] == MOVED[(workflow, job)]
    else:
        assert spec["runs-on"] == pool(MOVED[(workflow, job)])


def test_test_count_timeout_holds_three_times_its_slowest_recent_run():
    slowest_seconds = 311  # Tests run 38364025608: the 3.12 leg hit the old five minute timeout
    assert workflows()["test.yml"]["jobs"]["test-count"]["timeout-minutes"] * 60 >= 3 * slowest_seconds


def test_no_job_resolves_a_hosted_runner_for_a_trusted_actor():
    hosted = sorted(
        f"{name}:{job} on {github['event_name']} by {github['actor']}"
        for (name, job), spec in runner_jobs().items()
        if (name, job) not in HOSTED
        for github in TRUSTED_EVENTS
        if resolve(str(spec.get("runs-on", "")), **github) not in {LIGHT, STANDARD}
    )
    assert hosted == []


@pytest.mark.parametrize("triggering", ["nestorcolt", "agenticore-app[bot]", "tcc-main-ci[bot]"])
@pytest.mark.parametrize("name", ["push", "merge_group"])
@pytest.mark.feature("landing-proof")
def test_trusted_reruns_of_queue_runs_keep_the_classified_anton_pool(name: str, triggering: str) -> None:
    github = event(name, actor="github-merge-queue[bot]", triggering=triggering, ref="refs/heads/dev")
    hosted = sorted(
        f"{workflow}:{job}"
        for (workflow, job), spec in runner_jobs().items()
        if (workflow, job) not in HOSTED
        if resolve(str(spec.get("runs-on", "")), **github) != resolve(pool(MOVED[(workflow, job)]), **github)
    )
    assert hosted == []


@pytest.mark.parametrize("name", ["push", "merge_group"])
def test_untrusted_reruns_of_queue_runs_stay_hosted(name):
    github = event(name, actor="github-merge-queue[bot]", triggering="stranger", ref="refs/heads/dev")
    assert all(resolve(str(spec["runs-on"]), **github) == "ubuntu-latest" for spec in runner_jobs().values())


def test_untrusted_and_fork_runs_fall_back_to_hosted_runners():
    leaked = sorted(
        f"{name}:{job} on {github['event_name']} by {github['actor']}"
        for (name, job), spec in runner_jobs().items()
        for github in UNTRUSTED_EVENTS
        if resolve(str(spec.get("runs-on", "")), **github) != "ubuntu-latest"
    )
    assert leaked == []


@pytest.mark.feature("own-jobs-run-at-home")
def test_only_a_job_with_a_recorded_reason_names_a_hosted_machine() -> None:
    reasons = json.loads((WORKFLOWS.parent / "hosted-reasons.json").read_text())
    named = {f"{name}/{job}" for (name, job), spec in runner_jobs().items() if spec["runs-on"] == "ubuntu-latest"}
    assert named == set(reasons) == {f"{name}/{job}" for name, job in HOSTED}
    assert list(reasons) == sorted(reasons)


@pytest.mark.feature("own-jobs-run-at-home")
@pytest.mark.parametrize(
    "workflow",
    ["ci-charts.yml", "ci-docker-image.yml", "dev-push.yml", "dev-short.yml", "pages.yml", "swarm-dev-images.yml"],
)
def test_a_push_to_dev_by_the_operator_names_no_hosted_machine(workflow: str) -> None:
    pushed = event("push", ref="refs/heads/dev")
    jobs = {job: spec for (name, job), spec in runner_jobs().items() if name == workflow}
    assert jobs
    assert {job: resolve(spec["runs-on"], **pushed) for job, spec in jobs.items()} == {
        job: MOVED[(workflow, job)] for job in jobs
    }


def test_every_hosted_job_stays_on_a_hosted_runner():
    jobs = runner_jobs()
    for name, job in OIDC:
        permissions = {**workflows()[name].get("permissions", {}), **jobs[(name, job)].get("permissions", {})}
        assert permissions.get("id-token") == "write", f"{name}:{job}"
        assert jobs[(name, job)]["runs-on"] == "ubuntu-latest", f"{name}:{job}"
    for name, job in PROTECTED | TARGET | CLASSED:
        assert jobs[(name, job)]["runs-on"] == "ubuntu-latest", f"{name}:{job}"
    behind = {
        (name, job)
        for name, workflow in workflows().items()
        for job, spec in workflow["jobs"].items()
        if spec.get("uses") == EXECUTOR_CALL
    }
    assert behind <= set(MOVED)
    assert set(jobs) | behind | CONSOLIDATED == set(MOVED) | HOSTED | CONSOLIDATED


@pytest.mark.feature("release-changelog-model-call-at-home")
def test_only_the_explain_job_carries_the_changelog_model_key_and_takes_its_sister_jobs_home_runner() -> None:
    jobs = workflows()["changelog.yml"]["jobs"]
    carriers = sorted(job for job, spec in jobs.items() if "CHANGELOG_LITELLM_KEY" in json.dumps(spec))
    assert carriers == ["explain"]
    assert jobs["explain"]["runs-on"] == jobs["changelog"]["runs-on"] == pool(LIGHT)
    assert jobs["changelog"]["needs"] == "explain"


@pytest.mark.feature("proofs-tests-job-runs-on-the-light-pool")
def test_the_proofs_tests_job_runs_on_the_light_pool_only_for_trusted_actors() -> None:
    proofs = workflows()["proofs.yml"]["jobs"]
    plan = proofs["tests-plan"]
    assert (plan["uses"], CLASS_POOLS[plan["with"]["pool"]]) == (EXECUTOR_CALL, LIGHT)
    assert proofs["tests-leg"]["runs-on"] == pool(STANDARD)
    assert proofs["tests"]["runs-on"] == pool(LIGHT)


@pytest.mark.feature("proofs-tests-docker-job-keeps-the-docker-pool")
def test_the_proofs_docker_tests_proof_runs_the_tests_job_on_the_docker_pool() -> None:
    proofs = workflows()["proofs.yml"]
    jobs = proofs["jobs"]
    assert "tests-docker" in proofs[True]["workflow_dispatch"]["inputs"]["proof"]["options"]
    docker, leg = jobs["tests-docker"], jobs["tests-leg"]
    assert (docker["uses"], docker["with"]["pool"]) == (EXECUTOR_CALL, "standard")
    assert leg["steps"][-1]["uses"] == f"./.github/jobs/{context(docker)['job']}"
    assert leg["timeout-minutes"] == context(docker)["minutes"]
    held = leg["steps"][-1]["with"]["context"]
    asked = held.replace("matrix.paths || inputs.tests", "inputs.tests").replace("${{ toJSON(matrix.leg) }}", "null")
    assert docker["with"]["command"] == asked.replace("{", '{"job": "proofs/focused-tests", "minutes": 15, ', 1)


def test_jobs_with_service_or_job_containers_run_on_the_docker_pool():
    for (name, job), spec in runner_jobs().items():
        if (name, job) in HOSTED:
            continue
        if "services" in spec or "container" in spec:
            assert MOVED.get((name, job)) == STANDARD, f"{name}:{job}"


def test_the_expression_reader_tells_trusted_from_untrusted_runs():
    assert resolve(pool(LIGHT), **event("pull_request")) == LIGHT
    assert resolve(pool(LIGHT), **event("pull_request", head="stranger/agentihooks")) == "ubuntu-latest"
    assert resolve(pool(LIGHT), **event("pull_request_target")) == "ubuntu-latest"
    assert resolve("ubuntu-latest", **event("push")) == "ubuntu-latest"
    assert resolve(pool(STANDARD), **event("merge_group", actor="github-merge-queue[bot]")) == STANDARD


def test_every_standard_job_the_tests_run_calls_keeps_one_pool_for_every_event() -> None:
    called = {spec["uses"].rsplit("/", 1)[1] for spec in workflows()["test.yml"]["jobs"].values() if "uses" in spec}
    jobs = runner_jobs()
    standard = {key for key, spec in jobs.items() if key[0] in called and "'anton-oss'" in spec["runs-on"]}
    assert standard > {("writer-lock.yml", "scenario")}
    assert {key: MOVED[key] for key in standard} == dict.fromkeys(standard, STANDARD)
    merge_group = event("merge_group", actor="github-merge-queue[bot]")
    for key in standard:
        runs_on = jobs[key]["runs-on"]
        assert resolve(runs_on, **merge_group) == STANDARD, key
        assert resolve(runs_on, **event("pull_request")) == STANDARD, key
        assert resolve(runs_on, **event("push", actor="github-merge-queue[bot]", ref="refs/heads/dev")) == STANDARD, key
