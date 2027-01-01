"""Dev promotion watch: the newest finished gate run, Tests dispatched on dev, files one urgent ci task per failed job and
raises a ledger alert; the failed jobs that failed on CI infrastructure (a lost runner, a fetch timeout, a server
outage), and the failed jobs whose own error is the missing output of such a unit shard, share one infrastructure
outage that the alert names and that files no task. The next green run whose promote job succeeded clears the alert and
closes the tasks a test pins (`fixer_pin`), at most `CLOSE_BATCH` a pass. A job of an unfinished or cancelled dev
gate run that no runner took within an hour counts as red too: it files a fixer task naming the job and its runner
label.

The tick calls it each pass; CI runners cannot reach the ledger, so the fixer tasks are filed from the machine that can.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

from scripts import ci_jobs, gate_attempt
from scripts.ci_budget import GATE
from scripts.inbox.store import InboxStore
from scripts.swarm import capacity, dev_red, done_gate, fixer_pin, github_reads, naming, promotion_owner, release_wait
from scripts.swarm.ledger_client import pass_state
from scripts.swarm.ledger_events import Mail, iso_ms
from scripts.swarm.store import PREFIX
from scripts.swarm_ledger import ledger_alerts, ledger_comments

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import RedisStore, SwarmConfig

JOBS_JQ = ".jobs[] | {id, name, conclusion, check_run_url, steps} | @json"
CALLED_JQ = "{referenced_workflows} | @json"
ANNOTATIONS_JQ = ".[] | {annotation_level, message} | @json"
FAILED = ("failure", "timed_out")
CLEAN = ("success", "skipped", "neutral")
STEP_EXIT = "Process completed with exit code 1."
OUTAGE = "infrastructure outage"
OUTAGE_SIGNS = (
    "Failed to resolve action download info",
    "Failed to download action",
    "Failed to download archive",
    "lost communication with the server",
    "The operation was canceled",
    *(f"The requested URL returned error: {code}" for code in (408, 502, 503, 504)),
    "this is not a code verdict",
)
SETUP_STEP = "Set up job"
TEST_STEP = "Run tests"
SHARD_JOB = "unit"
QUALITY_GATE_STEP = "SonarQube Quality Gate"
SHARD_CONSUMERS = (
    "sonar",
    "shard-check",
    "coverage-ratchet",
    "coverage-baseline",
    "flake-budget",
)
MISSING_SHARD_SIGNS = (
    "Missing coverage for shard ",
    "No shard durations at ",
    "collected tests did not run in exactly one of ",
    "head shard coverage missing: ",
    "baseline shard coverage missing: ",
    "No flake reports under ",
    "Wait for every planned shard",
    "Require every planned shard to pass",
    "No lost line is proven beside the red shards ",
)
UNPROVEN_LOSS = re.compile(
    r"No lost line is proven beside the red shards (\d+(?:, \d+)*) and \d+ lines are not judged\."
)
REFRESH_JOB = "refresh-durations"
LOST_SAMPLES_SIGN = "kept no samples from durations-"
REFRESH_MS = 60_000
SOURCE = "promotion"
SENDER = "swarm"
TASK_PREFIX = "promo-"
COVERS = "covers_job"
UNNAMED = "Promotion red: a dev job"
NOT_DUPLICATE = (
    "The promotion watch files one task per failed dev job and run, and holds a job's cause while its task is open."
)
HASH = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,}\b")
NUMBER = re.compile(r"\d+(?:[.:]\d+)*[A-Za-z]*")
FAILED_TEST = re.compile(
    r"^(?:\S+Z )?(?:\[gw\d+\] )?(?:\[ *\d+%\] )?(?:FAILED|ERROR) (tests/.+?)(?: - |(?:\s*$))", re.MULTILINE
)
MASTER_ITEM = (
    "Dev gate run {run_id} of Tests failed on new causes, so the swarm filed {tasks} in the {lane} lane and raised a "
    "promotion alert: {url}"
)
CLOSABLE = ("open", "blocked")
WORKING = ("claimed", "pr")
CLOSE_BATCH = 50
CLEARED = "A later dev gate run of Tests passed, so the swarm closed this promotion task."
REPLACED = "Dev gate run {run_id} of Tests failed on a new cause, so the swarm raised a new promotion alert."
HELD = "dev gate run {run_id} passed but its promote job did not succeed, so the promotion red stays open"
GATE_RUNS = f"repos/{{owner}}/{{repo}}/actions/workflows/{dev_red.WORKFLOW}/runs?branch=dev&event=workflow_dispatch&per_page=100"
NEWER_JQ = f".workflow_runs[] | {{id, conclusion, {dev_red.GRADED_JQ}}} | @json"
CONTAINS = ("ahead", "identical")
REPAIRED = "dev gate run {run_id} failed only on checks a newer dev gate run already passed"
UNTAKEN_RUNS_JQ = (
    f".workflow_runs[] | {{id, status, conclusion, {dev_red.GRADED_JQ}, html_url, run_started_at}} | @json"
)
UNTAKEN_JOBS_JQ = ".jobs[] | {id, name, status, conclusion, runner_name, labels, created_at, completed_at} | @json"
ACTIVE = ("queued", "in_progress", "pending", "requested", "waiting")
WAITING = ("queued", "pending")
UNTAKEN_MS = 3_600_000
UNTAKEN_CHECK_MS = 600_000
UNTAKEN_IDS = "untaken_job_ids"
UNREAD_PASSES = 3
UNREAD = f"its log could not be read in {UNREAD_PASSES} passes"


def key(slug: str, part: str) -> str:
    return ":".join((PREFIX, slug, SOURCE, part))


def _read(repo_dir: str, endpoint: str, jq: str, run: Callable, pages: tuple = ("--paginate",)) -> list[dict]:
    output = github_reads.rest(
        "swarm.promotion_watch",
        ["api", endpoint, *pages, "--jq", jq],
        run,
        **github_reads.location(repo_dir),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return [json.loads(line) for line in output.splitlines() if line]


def jobs(repo_dir: str, run_id: int, run: Callable = subprocess.run) -> list[dict]:
    return _jobs(repo_dir, run_id, JOBS_JQ, run)


def _jobs(repo_dir: str, run_id: int, jq: str, run: Callable[..., Any]) -> list[dict[str, Any]]:
    url = f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}"
    found = _read(repo_dir, f"{url}/jobs?per_page={ci_jobs.PAGE}", jq, run)
    return ci_jobs.logical(found, lambda: _read(repo_dir, url, CALLED_JQ, run, pages=())[0])


def listed_step(job: dict[str, Any], step: str) -> str:
    """Return the step GitHub lists for a step of the job: behind the protected executor, the one that carries it."""
    return ci_jobs.CARRIER_STEP if job.get("protected") else step


def repaired(repo_dir: str, last: dict, failed: list[str], run: Callable = subprocess.run) -> set[str]:
    passed: set[str] = set()
    with contextlib.suppress(*dev_red.READ_ERRORS):
        for newer in _read(repo_dir, GATE_RUNS, NEWER_JQ, run, pages=()):
            if newer["id"] <= last["id"] or not gate_attempt.counts(newer) or set(failed) <= passed:
                continue
            if newer["head_sha"] != last["head_sha"]:
                compare = f"repos/{{owner}}/{{repo}}/compare/{last['head_sha']}...{newer['head_sha']}"
                if _read(repo_dir, compare, "{status} | @json", run, pages=())[0]["status"] not in CONTAINS:
                    continue
            passed |= {j["name"] for j in jobs(repo_dir, newer["id"], run) if j["conclusion"] == "success"}
    return passed & set(failed)


def cause(repo_dir: str, job: dict, run: Callable = subprocess.run) -> str:
    detail = [s["name"] for s in job.get("steps") or [] if s.get("conclusion") in FAILED]
    if job.get("check_run_url"):
        found = _read(repo_dir, f"{job['check_run_url']}/annotations?per_page=100", ANNOTATIONS_JQ, run)
        detail += [
            a["message"] for a in found if a["annotation_level"] == "failure" and a["message"] not in ("", STEP_EXIT)
        ]
    return f"{job['name']}: {'; '.join(detail)}"


def runner_lost(job: dict, why: str) -> bool:
    steps = {s["name"]: s.get("conclusion") for s in job.get("steps") or []}
    return (
        any(sign in why for sign in OUTAGE_SIGNS)
        or steps.get(SETUP_STEP) in FAILED
        or (
            (test_step := listed_step(job, TEST_STEP)) in steps
            and steps[test_step] not in ("success", *FAILED)
            and not any(conclusion in FAILED for conclusion in steps.values())
        )
    )


def starves(failed: tuple[str, str], shards_lost: bool) -> bool:
    job = failed[0].split(" (")[0]
    if job == REFRESH_JOB:
        return LOST_SAMPLES_SIGN in failed[1]
    if QUALITY_GATE_STEP in failed[1]:
        return False
    return shards_lost and job in SHARD_CONSUMERS and any(sign in failed[1] for sign in MISSING_SHARD_SIGNS)


def outages(
    causes: list[tuple[str, str]], named: dict[str, dict[str, Any]], read: dict[str, set[str] | None]
) -> list[tuple[str, str]]:
    """Fold the jobs that lost their runner into one outage; a job whose log names a failed test is never one."""
    gone = [(job, why) for job, why in causes if not read.get(job) and runner_lost(named[job], why)]
    if not gone:
        return causes
    shards_lost = any(job.split(" (")[0] == SHARD_JOB for job, _ in gone)
    split_lost = any(job.split(" (")[0] == "split" for job, _ in gone)
    starved = [
        c
        for c in causes
        if c not in gone
        and (
            starves(c, shards_lost)
            or split_lost
            and any(f"Artifact not found for name: {artifact}-" in c[1] for artifact in ("split", "collected"))
        )
    ]
    signs = [sign for sign in OUTAGE_SIGNS if any(sign in why for _, why in gone)]
    because = "; ".join(signs) or f"{SETUP_STEP} failed or {TEST_STEP} never ran"
    names = ", ".join(job for job, _ in gone)
    why = f"{OUTAGE}: the jobs {names} failed on CI infrastructure, so no code change is due ({because})"
    if starved:
        why += f"; the jobs {', '.join(job for job, _ in starved)} failed for want of their unit shard output"
    return [(OUTAGE, why), *[cause for cause in causes if cause not in gone and cause not in starved]]


def failing_tests(repo: str, job: dict, run: Callable) -> set[str]:
    if job["name"].split(" (")[0] != SHARD_JOB or not job.get("id"):
        return set()
    test_step = listed_step(job, TEST_STEP)
    if not any(s["name"] == test_step and s.get("conclusion") in FAILED for s in job.get("steps") or []):
        return set()
    log = github_reads.rest(
        "swarm.promotion_watch",
        ["api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job['id']}/logs", "--allow-escape-sequences"],
        run,
        **github_reads.location(repo),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    return set(FAILED_TEST.findall(log))


def read_tests(
    redis: StoreClient, slug: str, run_id: int, failed: list[dict[str, Any]], repo: str, run: Callable[..., Any]
) -> dict[str, set[str] | None]:
    """Return the failing tests each job's log names, None for a log no pass of UNREAD_PASSES could read.

    A log unreadable in fewer passes raises its read error, after the other logs were read so that all count this pass.
    A read that timed out raises at once, so one pass waits for few of them.
    """
    counts, pending = key(slug, "unread-logs"), None
    tests: dict[str, set[str] | None] = {}
    for job in failed:
        field = f"{run_id}:{job.get('id')}"
        tests[job["name"]] = None
        if int(redis.hget(counts, field) or 0) >= UNREAD_PASSES:
            continue
        try:
            tests[job["name"]] = failing_tests(repo, job, run)
        except dev_red.READ_ERRORS as exc:
            if redis.hincrby(counts, field, 1) >= UNREAD_PASSES:
                continue
            if isinstance(exc, subprocess.TimeoutExpired):
                raise
            pending = exc
    if pending:
        raise pending
    return tests


def test_causes(
    causes: list[tuple[str, str]], named: dict[str, dict], read: dict[str, set[str] | None]
) -> list[tuple[str, str]]:
    groups: dict[str, list[str]] = {}
    remaining = []
    for job, why in causes:
        tests = read.get(job, set())
        if tests is None:
            why = f"{why}; {UNREAD}"
        if not tests or any(
            s["name"] != listed_step(named[job], TEST_STEP) and s.get("conclusion") in FAILED
            for s in named[job].get("steps") or []
        ):
            remaining.append((job, why))
        for test in sorted(tests or ()):
            groups.setdefault(test, []).append(job)
    jobs = [job for jobs in groups.values() for job in jobs]
    consequences = [(job, why) for job, why in remaining if coverage_consequence(job, why, jobs)]
    grouped = []
    for test, jobs in groups.items():
        identity = f"unit test {test}"
        detail = f"{identity}: failed in {', '.join(jobs)}"
        if consequences:
            detail += "; consequences: " + "; ".join(why for _, why in consequences)
        grouped.append((identity, detail))
    return [*grouped, *[cause for cause in remaining if cause not in consequences]]


def fixer_causes(
    causes: list[tuple[str, str]], named: dict[str, dict[str, Any]], read: dict[str, set[str] | None]
) -> list[tuple[str, str]]:
    independent = {job for job, _ in outages(causes, named, read)}
    found = []
    for job, why in causes:
        tests = read.get(job, set())
        if tests:
            why += "; failing tests: " + ", ".join(sorted(tests))
        elif tests is None:
            why += f"; {UNREAD}"
        if job not in independent:
            why += f"; {OUTAGE}"
        found.append((job, why))
    return found


def coverage_consequence(job: str, why: str, jobs: list[str]) -> bool:
    name = job.split(" (")[0]
    shards = {match[1] for unit in jobs if (match := re.fullmatch(r"unit \(3\.12, (\d+)\)", unit))}
    if name == "coverage-ratchet":
        missing = {shard for listed in UNPROVEN_LOSS.findall(why) for shard in listed.split(", ")}
        allowed = {"Name the lost lines beside the red shards"}
        consequence = UNPROVEN_LOSS
    elif name == "sonar":
        missing = set(re.findall(r"Missing coverage for shard (\d+)", why))
        allowed = {"Wait for the coverage merge", "Hold the Delivery L2 conditions", "Require every shard's coverage"}
        consequence = re.compile(r"Missing coverage for shard \d+")
    else:
        return False
    return (
        bool(missing)
        and missing <= shards
        and all(
            part in allowed
            or consequence.fullmatch(part)
            or re.fullmatch(r"Process completed with exit code \d+\.", part)
            for part in why.removeprefix(f"{job}: ").split("; ")
        )
    )


def normal(job: str, why: str) -> str:
    if job.startswith("unit test "):
        return job
    detail, marker, tests = why.removeprefix(job).partition("; failing tests: ")
    return job + NUMBER.sub("#", HASH.sub("#", detail)) + marker + tests


def failed_jobs(found: list[dict]) -> list[str]:
    failed = sorted({j["name"] for j in found if j["conclusion"] in FAILED})
    if dev_red.only_beside(failed):
        return []
    failed = [name for name in failed if not dev_red.beside(name)]
    return [name for name in failed if name != GATE] or failed


def promoted(found: list[dict]) -> bool:
    runs = [j["conclusion"] for j in found if j["name"].split(" / ")[0] == dev_red.PROMOTE_JOB]
    return bool(runs) and all(conclusion == "success" for conclusion in runs)


def title(job: str) -> str:
    named = "Promotion red: " + " ".join(re.sub(r"[—–_/]", " ", job).split())
    return UNNAMED if ledger_comments.problems(named, "item") else named


def _promotion_tasks(doc: dict) -> list[dict]:
    return [t for t in doc.get("tasks", []) if t["id"].startswith(TASK_PREFIX)]


def _live_alerts(doc: dict) -> list[dict]:
    return [a for a in doc.get("alerts", []) if a.get("source") == SOURCE and a.get("state") != "done"]


def _alerted(doc: dict, run_id: int) -> bool:
    return bool(_live_alerts(doc)) or any(
        a.get("source") == SOURCE and f"gate run {run_id} " in a["text"] for a in doc.get("alerts", [])
    )


def _held_causes(redis: StoreClient, slug: str, doc: dict[str, Any]) -> set[str]:
    filed = redis.hgetall(key(slug, "jobs"))
    live = {t["id"] for t in _promotion_tasks(doc) if t.get("state") != "done"}
    if gone := [task_id for task_id in filed if task_id not in live]:
        redis.hdel(key(slug, "jobs"), *gone)
    covering = {t[COVERS] for t in doc.get("tasks", []) if t.get(COVERS) and t.get("state") != "done"}
    return {why for task_id, why in filed.items() if task_id in live} | covering


class FailureCauses(NamedTuple):
    jobs: list[tuple[str, str]]
    diagnostics: list[tuple[str, str]] | None = None


def _red(
    slug: str,
    store: RedisStore,
    ledger: LedgerClient,
    doc: dict[str, Any],
    last: dict[str, Any],
    failures: FailureCauses,
    repo: str,
) -> list[str]:
    causes, diagnostics = failures
    redis, run_id, sha, url = store.redis, last["id"], last["head_sha"], last["html_url"]
    held, present = _held_causes(redis, slug, doc), {t["id"] for t in doc.get("tasks", [])}
    alerted, ids = _alerted(doc, run_id), last.get(UNTAKEN_IDS)
    for previous in promotion_owner.history(repo, redis) - {slug}:
        state = pass_state(ledger, previous)
        held.update(_held_causes(redis, previous, state))
        alerted = alerted or _alerted(state, run_id)
    lane, actions, new = "", [], []
    covered = [normal(job, why) in held or job in held for job, why in causes]
    for n, (job, why) in enumerate(causes):
        task_id = f"{TASK_PREFIX}{run_id}-{ids[n] if ids else n}"
        if covered[n] or task_id in present:
            continue
        detail = why.removeprefix(job).removeprefix(": ").removesuffix(".")
        description = (
            f"The dev gate run {run_id} of Tests failed in the job {job} at commit {sha}: {url}. "
            + (f"Its cause: {detail}. " if detail else "")
            + "Fix it on dev in a commit that names this task and adds or changes a test for it; the swarm closes this "
            + "task when a later dev gate run passes."
        )
        lane = lane or _lane(store, slug)
        fields = {
            "task": task_id,
            "title": title(job),
            "lane": lane,
            "kind": "ci",
            "rank": "urgent",
            "contract": dict(fixer_pin.CONTRACT),
        }
        redis.hset(key(slug, "jobs"), task_id, normal(job, why))
        ledger.add_task(slug, {**fields, "description": description, "not_duplicate": NOT_DUPLICATE}, SENDER)
        actions.append(f"filed {task_id} for the failed dev job {job}")
        new.append((task_id, why))
    if new or not (alerted or (covered and all(covered))):
        named = [why.removesuffix(": ").removesuffix(".") for _, why in new] or [job for job, _ in causes]
        if diagnostics is not None:
            named = [why.removesuffix(": ").removesuffix(".") for _, why in diagnostics]
        actions += _alert(slug, ledger, doc, last, named)
    if new:
        actions += _tell_master(slug, store, last, [task_id for task_id, _ in new], lane)
    return actions


def _alert(slug: str, ledger: LedgerClient, doc: dict[str, Any], last: dict[str, Any], named: list[str]) -> list[str]:
    run_id = last["id"]
    for alert in _live_alerts(doc):
        ledger.close_alert(slug, alert["id"], REPLACED.format(run_id=run_id))
    head = f"Dev promotion is red: gate run {run_id} at commit {last['head_sha']} failed"
    tail = f". {last['html_url']}"
    where = f" in {', '.join(named)}" if named else ""
    ledger.raise_alert(slug, SOURCE, head + where[: ledger_alerts.MAX_OUTCOME - len(head) - len(tail)] + tail)
    return [f"raised the promotion alert for dev gate run {run_id}"]


def _tell_master(slug: str, store: RedisStore, last: dict[str, Any], new: list[str], lane: str) -> list[str]:
    mail = Mail(InboxStore(store.redis), store, slug)
    text = MASTER_ITEM.format(run_id=last["id"], tasks=", ".join(new), lane=lane, url=last["html_url"])
    if mail.send(f"promotion-{last['id']}", mail.master, text, ref=new[0]):
        return [f"told the master about the new promotion causes of dev gate run {last['id']}"]
    return []


def _lane(store, slug: str) -> str:
    seats = capacity.read(store, slug).get("effective", {}).get("ci")
    return "eng" if seats == 0 else "ci"


class Closing(NamedTuple):
    """What one pass did in one ledger: the tasks it tried to close, those left open with their words, and the rest."""

    actions: list[str]
    tried: set[str]
    left: dict[str, str]
    waiting: set[str]


def _green(
    slug: str,
    ledger: LedgerClient,
    doc: dict[str, Any],
    last: dict[str, Any],
    pins: fixer_pin.Pins,
    skip: set[str],
    room: int,
) -> Closing:
    """Close, in one write, at most ``room`` of the fixers a test pins, leaving out those in ``skip``, and the alerts."""
    run_id = last["id"]
    texts: dict[str, str] = {}
    left: dict[str, str] = {}
    waiting: set[str] = set()
    for task in [t for t in _promotion_tasks(doc) if t.get("state") in CLOSABLE and t["id"] not in skip]:
        if len(texts) >= room:
            waiting.add(task["id"])
            continue
        verdict = pins.judge(task)
        if not verdict.closes:
            left[task["id"]] = verdict.text
            continue
        texts[task["id"]] = f"{verdict.text or CLEARED} {last['html_url']}"
    closed = ledger.finish_tasks(slug, texts, dict(done_gate.DONE), SENDER, CLOSABLE)
    actions = [f"closed {task_id}, dev gate run {run_id} passed" for task_id in texts if task_id in closed]
    for alert in _live_alerts(doc):
        ledger.close_alert(slug, alert["id"], f"Dev gate run {run_id} of Tests passed.")
        actions.append(f"cleared the promotion alert, dev gate run {run_id} passed")
    return Closing(actions, set(texts), left, waiting)


def _recover(
    slug: str,
    redis: StoreClient,
    ledger: LedgerClient,
    doc: dict[str, Any],
    last: dict[str, Any],
    repo: str,
    pins: fixer_pin.Pins,
) -> tuple[list[str], int]:
    """Close at most ``CLOSE_BATCH`` tasks over the owner's and the former owners' ledgers; return the actions and how
    many tasks wait for the next pass. The fixers left open get their words once none waits."""
    actions: list[str] = []
    left: dict[str, dict[str, str]] = {}
    room, waiting = CLOSE_BATCH, 0
    for owner in [slug, *sorted(promotion_owner.history(repo, redis) - {slug})]:
        state = doc if owner == slug else pass_state(ledger, owner)
        mark = f"{last['id']}:{owner}:"
        skip = {sent.removeprefix(mark) for sent in redis.smembers(key(slug, "closing")) if sent.startswith(mark)}
        found = _green(owner, ledger, state, last, pins, skip, room)
        if found.tried:
            redis.sadd(key(slug, "closing"), *(mark + task_id for task_id in found.tried))
        _release(redis, owner, state, {*found.left, *found.waiting})
        actions += found.actions
        left[owner] = {task_id: text for task_id, text in found.left.items() if text}
        room -= len(found.tried)
        waiting += len(found.waiting)
    if waiting:
        return [
            *actions,
            f"{waiting} promotion tasks wait for the next pass, dev gate run {last['id']} passed",
        ], waiting
    for owner, texts in left.items():
        if texts:
            ledger.comment_tasks(owner, texts, SENDER)
        actions += [f"left {task_id} open, no test pins it" for task_id in texts]
    return actions, waiting


def _release(redis: StoreClient, slug: str, doc: dict[str, Any], left: set[str]) -> None:
    held = left | {t["id"] for t in _promotion_tasks(doc) if t.get("state") in WORKING}
    if gone := [task_id for task_id in redis.hkeys(key(slug, "jobs")) if task_id not in held]:
        redis.hdel(key(slug, "jobs"), *gone)


def _late_red_release(repo: str, seen: int, run: Callable[..., Any]) -> dict[str, Any] | None:
    """The newest release when it ended red after a newer gate was already judged, unless the watch knows it."""
    newest = max(dev_red.releases(repo, run), key=lambda release: release["id"], default=None)
    if newest is None or newest["id"] <= seen or newest["conclusion"] not in FAILED:
        return None
    return {**newest, "conclusion": "failure"}


class Unjudged(NamedTuple):
    """A run the watch has not judged, its jobs with those of its release, and the marks that say it was judged."""

    last: dict[str, Any]
    found: list[dict[str, Any]]
    marks: dict[str, int]


def _unjudged(redis: StoreClient, slug: str, repo: str, run: Callable[..., Any]) -> Unjudged | None:
    """The newest finished gate not judged yet, or a red release that ended after it was; none while its release runs."""
    last = dev_red.latest(repo, run)
    if last is None:
        return None
    if int(redis.get(key(slug, "seen")) or 0) >= last["id"]:
        late = _late_red_release(repo, int(redis.get(key(slug, "release-seen")) or 0), run)
        return Unjudged(late, jobs(repo, late["id"], run), {"release-seen": late["id"]}) if late else None
    found, marks = jobs(repo, last["id"], run), {"seen": last["id"]}
    red_names = [j["name"] for j in found if j["conclusion"] not in CLEAN]
    release = dev_red.release_of(repo, last["id"], run) if dev_red.releasable(red_names) else None
    if release is None:
        return Unjudged(last, found, marks)
    if release["status"] != "completed":
        return None
    if release["conclusion"] in FAILED:
        last = {**last, "conclusion": "failure", "html_url": release["html_url"]}
        marks["release-seen"] = release["id"]
    return Unjudged(last, [*found, *jobs(repo, release["id"], run)], marks)


def _refresh(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: LedgerClient,
    doc: dict,
    now_ms: int,
    run: Callable = subprocess.run,
) -> list[str]:
    redis = store.redis
    if naming.PROOF_RE.fullmatch(slug) or now_ms - int(redis.get(key(slug, "checked")) or 0) < REFRESH_MS:
        return []
    redis.set(key(slug, "checked"), now_ms)
    try:
        repo = release_wait.named_repository(config)
        unjudged = _unjudged(redis, slug, repo, run)
        if unjudged is None:
            return []
        last, found, marks = unjudged
        red_names = [j["name"] for j in found if j["conclusion"] not in CLEAN]
        released = dev_red.released(red_names, promoted(found))
        failed = [] if released else failed_jobs(found)
        named = {j["name"]: j for j in found}
        red = bool(failed) and last["conclusion"] == "failure"
        held = repaired(repo, last, failed, run) if red else set()
        failed = [job for job in failed if job not in held]
        causes = [(job, cause(repo, named[job], run)) for job in failed]
        read = read_tests(redis, slug, last["id"], [named[job] for job, _ in causes], repo, run)
        diagnostics = test_causes(outages(causes, named, read), named, read)
        causes = fixer_causes(causes, named, read)
    except dev_red.READ_ERRORS as exc:
        error = getattr(exc, "stderr", None) or str(exc)
        print(f"promotion watch skipped, reading dev gate runs failed: {error}", file=sys.stderr)
        return []
    if held and not failed:
        actions = [REPAIRED.format(run_id=last["id"])]
    elif last["conclusion"] == "failure" and not (released or dev_red.only_beside(red_names)):
        actions = _red(slug, store, ledger, doc, last, FailureCauses(causes, diagnostics), config.repo)
    elif not promoted(found):
        actions = [HELD.format(run_id=last["id"])]
    else:
        site = last["html_url"].partition("/actions/")[0]
        pins = fixer_pin.Pins(last["head_sha"], site, lambda url, jq, pages: _read(repo, url, jq, run, pages))
        actions, waiting = _recover(slug, redis, ledger, doc, last, config.repo, pins)
        actions += release_wait.announce(Mail(InboxStore(redis), store, slug), config, last["id"], last["html_url"])
        if waiting:
            return actions
        if pins.unread and redis.hincrby(key(slug, "unread-logs"), f"{last['id']}:pins", 1) < UNREAD_PASSES:
            return actions
    for name, number in marks.items():
        redis.set(key(slug, name), number)
    redis.delete(key(slug, "unread-logs"), key(slug, "closing"))
    return actions


def _job_wait_ms(job: dict[str, Any], now_ms: int) -> int:
    if (
        dev_red.beside(job["name"])
        or job.get("runner_name")
        or not (job.get("status") in WAITING or job.get("conclusion") == "cancelled")
    ):
        return 0
    ended = iso_ms(job["completed_at"]) if job.get("completed_at") else now_ms
    waited = ended - iso_ms(job["created_at"])
    return waited if waited >= UNTAKEN_MS else 0


def _untaken(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: LedgerClient,
    doc: dict[str, Any],
    now_ms: int,
    run: Callable[..., Any] = subprocess.run,
) -> list[str]:
    redis = store.redis
    if now_ms - int(redis.get(key(slug, "untaken-checked")) or 0) < UNTAKEN_CHECK_MS:
        return []
    redis.set(key(slug, "untaken-checked"), now_ms)
    read = key(slug, "untaken-read")
    with contextlib.suppress(*dev_red.READ_ERRORS):
        repo = release_wait.named_repository(config)
        gates = _read(repo, GATE_RUNS, UNTAKEN_RUNS_JQ, run, pages=())
        releases = _read(repo, dev_red.RELEASES, dev_red.RELEASE_JQ, run, pages=())
        listed = list({last["id"]: last for last in [*gates, *releases]}.values())
        if stale := redis.smembers(read) - {str(r["id"]) for r in listed}:
            redis.srem(read, *stale)
        for last in listed:
            cancelled = last.get("conclusion") == "cancelled"
            if not (cancelled or last.get("status") in ACTIVE) or redis.sismember(read, str(last["id"])):
                continue
            if now_ms - iso_ms(last["run_started_at"]) < UNTAKEN_MS:
                continue
            found = _jobs(repo, last["id"], UNTAKEN_JOBS_JQ, run)
            if cancelled:
                redis.sadd(read, str(last["id"]))
            idle = [(job, waited) for job in found if (waited := _job_wait_ms(job, now_ms))]
            if idle:
                causes = [
                    (
                        job["name"],
                        f"{job['name']}: no runner with the label {', '.join(job.get('labels') or [])} "
                        f"took it in {waited // 60_000} minutes",
                    )
                    for job, waited in idle
                ]
                ids = [int(job["id"]) for job, _ in idle]
                if actions := _red(
                    slug, store, ledger, doc, {**last, UNTAKEN_IDS: ids}, FailureCauses(causes), config.repo
                ):
                    return actions
    return []


def refresh(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    ledger: LedgerClient,
    doc: dict,
    now_ms: int,
    run: Callable = subprocess.run,
) -> list[str]:
    if naming.PROOF_RE.fullmatch(slug):
        return []
    with promotion_owner.intake(slug, config.repo, store) as owner:
        if owner != slug:
            return []
        record = promotion_owner.key(config.repo)
        seen = max(int(store.redis.hget(record, "seen") or 0), int(store.redis.get(key(slug, "seen")) or 0))
        if seen:
            store.redis.set(key(slug, "seen"), seen)
        actions = _refresh(slug, config, store, ledger, doc, now_ms, run)
        if not actions:
            actions = _untaken(slug, config, store, ledger, doc, now_ms, run)
        if handled := store.redis.get(key(slug, "seen")):
            store.redis.hset(record, "seen", handled)
        return actions
