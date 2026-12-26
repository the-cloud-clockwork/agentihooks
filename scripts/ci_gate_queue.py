import json
import os
import time
from collections.abc import Callable, Collection, Mapping
from copy import deepcopy
from typing import Any, cast

import scripts.ci_budget.jobs
from scripts.ci_budget import rate_limit
from scripts.ci_gate_shards import POLL_SECONDS, api
from scripts.ci_queue_fail_fast import logged_loss

read_jobs = cast("Callable[[str, int], list[dict[str, Any]]]", scripts.ci_budget.jobs.read_jobs)

__all__ = [
    "ANNOUNCED",
    "Any",
    "Callable",
    "Collection",
    "DEADLINE_SECONDS",
    "GATE_NAME",
    "JOB_PAGE",
    "LAB_VERDICT",
    "MUTATION",
    "Mapping",
    "POLL_SECONDS",
    "QUEUE_LAB",
    "REQUIRED",
    "SKIPPED",
    "SPLIT",
    "SUMMARY_NAME",
    "_ordered",
    "api",
    "cast",
    "checked",
    "current",
    "deepcopy",
    "inventory",
    "json",
    "lab_results",
    "logged_loss",
    "main",
    "normalize",
    "originals",
    "os",
    "rate_limit",
    "read_jobs",
    "recovery",
    "scripts",
    "time",
    "verify",
    "watch",
    "watcher",
]


GATE_NAME = "${{ github.event_name == 'merge_group' && 'Gate — Required' || 'queue-fail-fast' }}"
SUMMARY_NAME = "${{ github.event_name == 'merge_group' && 'Queue gate summary' || 'Gate — Required' }}"
REQUIRED = {"select", "split", "test-count", "shard-check", "coverage-ratchet"}
QUEUE_LAB = ("test-count", "shard-check", "unit")
# Polls spend the App installation's shared hourly quota: one jobs call while an attempt has at most 100 jobs.
JOB_PAGE = 100
# Ends before the dev merge queue check timeout (45 minutes) so the run reports its own failure first.
DEADLINE_SECONDS = 40 * 60
SKIPPED = {
    "unit-selected",
    "lint",
    "docs",
    "sonar",
    "mutation-plan",
    "mutation-stats",
    "mutation",
    "swarm-image",
    "worker-image",
    "brain-smoke",
    "writer-lock",
    "install-smoke",
    "kind-due",
    "helm-kind",
    "semgrep",
    "ledger-load",
    "stage-budget",
    "reuse",
    "dep-manifest",
}

# A promotion gate the protected grader accepts before the pull request that adds it lands.
ANNOUNCED = {"install-smoke", "dep-manifest", "type-gate"}
SPLIT = {"collect", "lint-actions"}
MUTATION = {"mutation-plan", "mutation-stats", "mutation"}
LAB_VERDICT = {"lab-verdict"}


def inventory(
    jobs: list[dict[str, Any]], expected: set[str], graded: Collection[str] = ()
) -> dict[str, dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for job in jobs:
        name = job["name"]
        base = name.split(" (", 1)[0]
        if base not in REQUIRED | SKIPPED | {"unit", "unit rerun", "unit-lost"}:
            continue
        key = name if base in {"unit", "unit rerun"} and "${{" not in name else base
        if key in groups:
            raise ValueError(f"Duplicate queue job: {name}")
        groups[key] = job
        if base == "unit" and name not in expected and (key != base or "unit" not in graded):
            raise ValueError(f"Unplanned original shard: {name}")
        if base == "unit rerun" and key != base and name.replace("unit rerun", "unit", 1) not in expected:
            raise ValueError(f"Unplanned recovery shard: {name}")
        if base == "shard-check" and name != ("shard-check" if "shard-check" in graded else "shard-check (3.12)"):
            if (name, job["status"], job.get("conclusion")) != ("shard-check", "completed", "skipped"):
                raise ValueError(f"Unexpected shard checker: {name}")
    return groups


def lab_results(lab: Mapping[str, Any] | None) -> dict[str, str]:
    if lab is None:
        return {}
    outputs: Mapping[str, Any] = lab.get("outputs") or {}
    authority: object = json.loads(outputs.get("authoritative") or "{}")
    if not isinstance(authority, dict):
        raise ValueError("The lab verdict published no authoritative object")
    if lab.get("result") not in {"success", "skipped"}:
        raise ValueError(f"The lab verdict job ended {lab.get('result')}")
    held = cast("dict[str, object]", authority)
    results = {gate: str(outputs.get(f"lab_{gate}") or "") for gate in QUEUE_LAB if held.get(gate) is True}
    graded = {gate: result for gate, result in results.items() if result}
    for gate, result in graded.items():
        if result != "success":
            raise ValueError(f"Lab verdict did not pass: {gate}")
    return graded


def checked(job: dict[str, Any] | None, conclusion: str) -> bool:
    if job is None or job["status"] != "completed":
        return False
    if job.get("conclusion") != conclusion:
        raise ValueError(f"Unexpected queue result: {job['name']}")
    return True


def originals(
    groups: dict[str, dict[str, Any]], expected: set[str], lost: Callable[[dict[str, Any]], bool]
) -> tuple[set[str], bool]:
    recovered: set[str] = set()
    finished = True
    for name in expected:
        job = groups.get(name)
        if job is None or job["status"] != "completed":
            finished = False
        elif job.get("conclusion") != "success":
            if job.get("conclusion") not in {"failure", "cancelled"} or not lost(job):
                raise ValueError(f"Original shard did not pass: {name}")
            recovered.add(name.replace("unit", "unit rerun", 1))
    return recovered, finished


def recovery(groups: dict[str, dict[str, Any]], recovered: set[str]) -> bool:
    reruns = {name for name in groups if name.startswith("unit rerun (")}
    if reruns - recovered:
        raise ValueError("A recovery shard did not replace a lost original")
    classified = checked(groups.get("unit-lost"), "success" if recovered else "skipped")
    if not recovered:
        skipped = checked(groups.get("unit rerun"), "skipped")
        return classified and skipped
    if "unit rerun" in groups:
        if groups["unit rerun"]["status"] != "completed":
            return False
        raise ValueError("Recovery matrix was skipped despite a lost original")
    passed = [checked(groups[name], "success") for name in reruns]
    return classified and recovered == reruns and all(passed)


def verify(
    jobs: list[dict[str, Any]],
    shards: list[int],
    lost: Callable[[dict[str, Any]], bool] = lambda job: False,
    lab: Mapping[str, Any] | None = None,
) -> bool:
    if not shards or any(type(shard) is not int or shard < 1 for shard in shards) or len(shards) != len(set(shards)):
        raise ValueError("The queue needs a nonempty unique positive shard plan")
    graded = lab_results(lab)
    expected: set[str] = set() if "unit" in graded else {f"unit (3.12, {shard})" for shard in shards}
    groups = inventory(jobs, expected, graded)
    recovered, originals_finished = originals(groups, expected, lost)
    finished = [checked(groups.get(name), "skipped" if name in graded else "success") for name in REQUIRED]
    if "unit" in graded:
        placeholders = [checked(groups.get(name), "skipped") for name in ("unit", "unit-lost", "unit rerun")]
        return all(finished) and all(placeholders)
    recovery_finished = recovery(groups, recovered) if originals_finished else False
    return all(finished) and originals_finished and recovery_finished


def watcher(runner: str, *, deferred: bool = False, lab: bool = False) -> dict[str, Any]:
    return {
        "name": GATE_NAME,
        "outputs": {"failed": "${{ steps.watch.outputs.failed }}"},
        "if": "${{ !cancelled() && (github.event_name != 'workflow_dispatch' || needs.admission.result == 'success') && (github.event_name != 'merge_group' || needs.reuse.outputs.reused != 'true') && github.event_name != 'pull_request' }}",
        "needs": ["split", "select", "reuse", "admission"]
        + (["shard-check"] if deferred else [])
        + (["lab-verdict"] if lab else []),
        "runs-on": runner,
        "timeout-minutes": 60,
        "steps": [
            {
                "uses": "actions/checkout@v4",
                "if": "github.event_name == 'merge_group'",
                "with": {
                    "ref": "${{ github.event.merge_group.base_sha }}",
                    "persist-credentials": False,
                },
            },
            {
                "name": "Mint the tcc main ci App token",
                "id": "app-token",
                "if": "github.event_name == 'merge_group'",
                "uses": "actions/create-github-app-token@v3.2.0",
                "with": {
                    "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                    "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
                    "repositories": "${{ github.event.repository.name }}",
                    "permission-actions": "write",
                    "permission-contents": "read",
                    "permission-pull-requests": "read",
                },
            },
            {
                "name": "Verify every queue gate while the units finish",
                "id": "watch",
                "if": "github.event_name == 'merge_group'",
                "env": {
                    "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
                    "QUEUE_PLAN": "${{ format('[{0}]', needs.split.outputs.queue_312) }}",
                    **({"LAB_VERDICT": "${{ toJSON(needs.lab-verdict) }}"} if lab else {}),
                },
                "run": 'python3 -m scripts.ci_gate_queue || { echo "failed=queue verification" >> "$GITHUB_OUTPUT"; exit 1; }',
            },
            {
                "name": "Cancel a rejected queue run",
                "if": "failure() && github.event_name == 'merge_group'",
                "env": {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"},
                "run": 'gh run cancel "$GITHUB_RUN_ID" -R "$GITHUB_REPOSITORY"',
            },
        ],
    }


def _ordered(jobs: dict[str, dict[str, Any]]) -> None:
    consumers = ("select", "collect", "test-count", "split", "unit")
    if "queue-order" not in jobs:
        if any(
            "queue-order" in (jobs.get(name, {}).get("needs") or [])
            or "needs.queue-order" in str(jobs.get(name, {}).get("if", ""))
            for name in consumers
        ):
            raise ValueError("The queue runner admission job is missing")
        return
    canonical = {
        "if": "github.event_name == 'merge_group'",
        "runs-on": jobs.get("select", {}).get("runs-on"),
        "permissions": {"contents": "read"},
        "steps": [
            {"uses": "actions/checkout@v4", "with": {"ref": "${{ github.sha }}", "persist-credentials": False}},
            {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}},
            {
                "name": "Mint the queue admission read token",
                "id": "app-token",
                "uses": "actions/create-github-app-token@v3.2.0",
                "with": {
                    "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
                    "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
                    "repositories": "${{ github.event.repository.name }}",
                    "permission-actions": "read",
                    "permission-contents": "read",
                },
            },
            {
                "name": "Admit queue runners after predecessor shard allocation",
                "env": {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"},
                "run": "python -m scripts.ci_queue_order",
            },
        ],
    }
    if jobs["queue-order"] != canonical:
        raise ValueError("The queue runner admission must use its exact reviewed job")
    prefix = "${{ !cancelled() && "
    clause = "(github.event_name != 'merge_group' || needs.queue-order.result == 'success') && "
    for name in consumers:
        job = jobs.get(name, {})
        needs, condition = job.get("needs"), job.get("if")
        if (
            not isinstance(needs, list)
            or cast("list[Any]", needs).count("queue-order") != 1
            or needs[-1] != "queue-order"
            or not isinstance(condition, str)
            or not condition.startswith(prefix + clause)
            or condition.count("needs.queue-order") != 1
        ):
            raise ValueError("The queue runner admission requires every exact scheduling prerequisite")
        job["needs"] = needs[:-1]
        job["if"] = prefix + condition.removeprefix(prefix + clause)
    del jobs["queue-order"]


FIRST_ATTEMPT = "!(github.ref == 'refs/heads/dev' && github.run_attempt == 1)"
LAB_EVENTS = (
    "github.event_name == 'pull_request' || github.event_name == 'merge_group' || "
    "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
)
NOT_QUEUED = "github.event_name != 'merge_group' && github.event_name != 'pull_request'"
RESERVED = {
    "reuse": (f"{NOT_QUEUED} && {FIRST_ATTEMPT}", NOT_QUEUED),
    "lab-authority": (f"({LAB_EVENTS}) && {FIRST_ATTEMPT}", LAB_EVENTS),
    "lab-verdict": (f"({LAB_EVENTS}) && {FIRST_ATTEMPT}", LAB_EVENTS),
    "gate-required": (f"${{{{ always() && {FIRST_ATTEMPT} }}}}", "${{ always() }}"),
    "test-summary": (f"${{{{ always() && {FIRST_ATTEMPT} }}}}", "${{ always() }}"),
}


def _unreserved(jobs: dict[str, dict[str, Any]]) -> None:
    """Grade the jobs that skip the first attempt of a gate run on dev, which only reserves its commit, as if they ran
    on it. Only the exact written condition of each named job is taken off; any other is graded as it stands."""
    for name, (reserved, condition) in RESERVED.items():
        if jobs.get(name, {}).get("if") == reserved:
            jobs[name]["if"] = condition


def normalize(workflows: dict[str, dict[Any, Any]]) -> dict[str, dict[Any, Any]]:
    normalized = deepcopy(workflows)
    for workflow in normalized.values():
        jobs = cast("dict[str, dict[str, Any]]", workflow.get("jobs") or {})
        dynamic = [
            job
            for job in jobs.values()
            if "Gate — Required" in job.get("name", "") and job.get("name") != "Gate — Required"
        ]
        if not dynamic:
            if "queue-order" in jobs:
                raise ValueError("Queue runner admission requires the reviewed queue context pair")
            continue
        _unreserved(jobs)
        summary, early = jobs.get("gate-required", {}), jobs.get("queue-fail-fast", {})
        if (
            len(dynamic) != 2
            or summary.get("name") != SUMMARY_NAME
            or early
            not in (
                watcher(cast(str, summary.get("runs-on"))),
                watcher(cast(str, summary.get("runs-on")), deferred=True),
                watcher(summary.get("runs-on", ""), lab=True),
                watcher(summary.get("runs-on", ""), deferred=True, lab=True),
            )
        ):
            raise ValueError("The early queue gate must use the exact reviewed context pair and verifier")
        if (
            jobs.get("reuse", {}).get("if")
            != "github.event_name != 'merge_group' && github.event_name != 'pull_request'"
        ):
            raise ValueError("The early queue gate requires the existing whole queue reuse exclusion")
        expected = REQUIRED | SKIPPED | {"unit", "unit-lost", "unit-rerun", "queue-fail-fast"}
        announced = expected | ANNOUNCED
        inventories = (expected, announced, announced | SPLIT, (announced | SPLIT) - MUTATION)
        needs = set(summary.get("needs", [])) - LAB_VERDICT
        if needs not in inventories and (needs | {"unit-selected"}) - {"sonar-prepare"} not in inventories:
            raise ValueError("The early queue gate must preserve the reviewed graded inventory")
        _ordered(jobs)
        summary["name"] = "Gate — Required"
        early["name"] = "queue-fail-fast"
    return normalized


def current(repository: str, ref: str, head: str) -> None:
    pages = cast("list[list[dict[str, Any]]]", api(f"repos/{repository}/git/matching-refs/{ref.removeprefix('refs/')}"))
    heads = [row["object"]["sha"] for page in pages for row in page if row["ref"] == ref]
    if heads != [head]:
        print("::error::queue group is no longer current")
        raise ValueError("The queue group is no longer current")


def watch(
    repository: str,
    run: str,
    attempt: str,
    shards: list[int],
    ref: str,
    head: str,
    lab: Mapping[str, Any] | None = None,
) -> None:
    verify([], shards, lab=lab)
    seen: dict[str, bool] = {}
    deadline = rate_limit.deadline = time.monotonic() + DEADLINE_SECONDS
    while time.monotonic() < deadline:
        current(repository, ref, head)
        jobs = read_jobs(f"repos/{repository}/actions/runs/{run}/attempts/{attempt}/jobs", JOB_PAGE)
        if verify(jobs, shards, lost=lambda job: logged_loss(repository, job, seen), lab=lab):
            current(repository, ref, head)
            return
        time.sleep(POLL_SECONDS)
    raise TimeoutError("Queue verification timed out before every expected job completed")


def main() -> None:
    if os.environ["GITHUB_EVENT_NAME"] != "merge_group":
        raise ValueError("The early queue gate runs only on merge_group")
    verdict = os.environ.get("LAB_VERDICT")
    rate_limit.budget("Queue verification", "start")
    try:
        bound = (
            os.environ["GITHUB_REPOSITORY"],
            os.environ["GITHUB_RUN_ID"],
            os.environ["GITHUB_RUN_ATTEMPT"],
            [row["shard"] for row in json.loads(os.environ["QUEUE_PLAN"])],
            os.environ["GITHUB_REF"],
            os.environ["GITHUB_SHA"],
        )
        if verdict is None:
            watch(*bound)
        else:
            watch(*bound, lab=json.loads(verdict))
    finally:
        rate_limit.budget("Queue verification", "end")
        rate_limit.report("Queue verification")


if __name__ == "__main__":
    main()
