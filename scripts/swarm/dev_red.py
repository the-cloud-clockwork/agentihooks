"""Tasks blocked because dev went red: swarm block records the failing dev Tests run, and the tick reopens each one
once a dev Tests run at or after it passes."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from scripts import ci_jobs, gate_attempt
from scripts.ci_budget import GATE
from scripts.ci_gate_dispatch import RELEASE
from scripts.swarm import github_reads
from scripts.swarm.ci_speed import WORKFLOW
from scripts.swarm.store import PREFIX

if TYPE_CHECKING:
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import RedisStore, SwarmConfig

ENDPOINTS = tuple(
    f"repos/{{owner}}/{{repo}}/actions/workflows/{WORKFLOW}/runs?branch=dev&event=workflow_dispatch&status={conclusion}&per_page=20"
    for conclusion in sorted(gate_attempt.ANSWERS)
)
GRADED_JQ = (
    'head_sha: (((.display_title // "") | capture("^Tests of (?<head>[0-9a-f]{40}) since ") | .head) // .head_sha)'
)
JQ = f".workflow_runs[] | {{id, conclusion, {GRADED_JQ}, html_url}} | @json"
REOPENED = "Dev Tests passed again after the red run that blocked this task, so the swarm reopened it."
BESIDE = (
    "mutation-start",
    "mutation-stats-seed",
    "mutation-plan",
    "mutation-stats",
    "mutation-refine",
    "mutation-probe",
    "mutation-replan",
    "mutation-shard",
    "mutation",
)
RED_JOBS = f"repos/{{{{owner}}}}/{{{{repo}}}}/actions/runs/{{run_id}}/jobs?per_page={ci_jobs.PAGE}"
PROMOTE_JOB = "promote"
RED_JQ = '.jobs[] | select(.conclusion | IN("success", "skipped", "neutral") | not) | .name'
RELEASES = f"repos/{{owner}}/{{repo}}/actions/workflows/{RELEASE}/runs?branch=dev&event=workflow_dispatch&per_page=100"
RELEASE_JQ = (
    '.workflow_runs[] | ((.display_title // "") | capture("^Release of (?<head>[0-9a-f]{40}) from gate [0-9]+$")) as $of '
    "| {id, status, conclusion, html_url, run_started_at, head_sha: $of.head, display_title} | @json"
)
READ_ERRORS = (subprocess.SubprocessError, OSError, ValueError, KeyError)


def key(slug: str) -> str:
    return ":".join((PREFIX, slug, "dev-red"))


def latest(repo_dir: str, run: Callable[..., Any] = subprocess.run) -> dict[str, Any] | None:
    """The newest finished gate, asked for by conclusion so that skipped and cancelled runs fill no page."""
    runs: list[dict[str, Any]] = []
    for endpoint in ENDPOINTS:
        output = github_reads.rest(
            "swarm.dev_red",
            ["api", endpoint, "--jq", JQ],
            run,
            **github_reads.location(repo_dir),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
        runs += [json.loads(line) for line in output.splitlines()]
    return max(filter(gate_attempt.answered, runs), key=lambda r: r["id"], default=None)


def beside(name: str) -> bool:
    """Whether the job runs beside the release, so its result holds no release and files no task."""
    return name.split(" (")[0] in BESIDE


def only_beside(red: Iterable[str]) -> bool:
    """Whether at least one job is red and each red one runs beside the release."""
    names = list(red)
    return bool(names) and all(map(beside, names))


def releasable(red: Iterable[str]) -> bool:
    """Whether no red job but the gate summary or one beside the release holds the release of the run back."""
    return all(name == GATE or beside(name) for name in red)


def released(red: Iterable[str], promoted: bool) -> bool:
    """Whether the run released: its release passed and only the gate summary or jobs beside the release are red."""
    return promoted and releasable(red)


def releases(repo_dir: str, run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    """The newest release runs, each named by its title after the commit and the gate run it releases."""
    output = github_reads.rest(
        "swarm.dev_red",
        ["api", RELEASES, "--jq", RELEASE_JQ],
        run,
        **github_reads.location(repo_dir),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    found = [json.loads(line) for line in output.splitlines()]
    return [release for release in found if " from gate " in str(release.get("display_title"))]


def release_of(repo_dir: str, gate: int, run: Callable[..., Any] = subprocess.run) -> dict[str, Any] | None:
    """The newest release run of a gate run."""
    own = [release for release in releases(repo_dir, run) if release["display_title"].endswith(f" from gate {gate}")]
    return max(own, key=lambda release: release["id"], default=None)


def passed(repo_dir: str, last: dict[str, Any], run: Callable[..., Any] = subprocess.run) -> bool:
    """Whether a finished dev gate run passed, one whose only red jobs run beside the release included."""
    if last["conclusion"] != "failure":
        return last["conclusion"] == "success"
    red = github_reads.rest(
        "swarm.dev_red",
        ["api", RED_JOBS.format(run_id=last["id"]), "--paginate", "--jq", RED_JQ],
        run,
        **github_reads.location(repo_dir),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.splitlines()
    if only_beside(red) or not releasable(red):
        return only_beside(red)
    release = release_of(repo_dir, last["id"], run)
    return released(red, release is not None and release["conclusion"] == "success")


def failing_run(repo_dir: str, run: Callable = subprocess.run) -> int | None:
    last = latest(repo_dir, run)
    return None if last is None or passed(repo_dir, last, run) else last["id"]


def hold(redis, slug: str, task_id: str, run_id: int | None) -> None:
    if run_id is None:
        redis.hdel(key(slug), task_id)
    else:
        redis.hset(key(slug), task_id, str(run_id))


def reopen_pass(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: LedgerClient,
    rows: dict[str, dict[str, Any]],
    run: Callable[..., Any] = subprocess.run,
) -> list[str]:
    held = {}
    for task_id, red in store.redis.hgetall(key(slug)).items():
        if rows.get(task_id, {}).get("state") == "blocked":
            held[task_id] = int(red)
        else:
            hold(store.redis, slug, task_id, None)
    if not held:
        return []
    try:
        last = latest(config.repo, run)
        green = last["id"] if last is not None and passed(config.repo, last, run) else 0
    except READ_ERRORS as exc:
        error = getattr(exc, "stderr", None) or str(exc)
        print(f"dev red reopen skipped, reading dev Tests runs failed: {error}", file=sys.stderr)
        return []
    actions = []
    for task_id in [task_id for task_id, red in held.items() if green >= red]:
        live = ledger.update_task(slug, task_id, {"state": "open", "claimed_by": ""}, if_state=("blocked",))
        rows[task_id].update(live)
        hold(store.redis, slug, task_id, None)
        if live.get("state") == "open":
            ledger.comment(slug, task_id, REOPENED, by="swarm")
            actions.append(f"task {task_id} reopened, dev Tests passed after the red run that blocked it")
    return actions
