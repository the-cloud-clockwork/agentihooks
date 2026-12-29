"""The CI lab scheduler: `Scheduler.tick` takes admitted heads from intake to completed lab check runs.

One pass reads new head events, admits trusted actors, holds each lane through its quiet window (a hotfix waits for
none), expands a head into units per gate from the git mirror, answers units from the verdict store, enqueues the
misses, reaps expired leases (one requeue, then lost), collects finished jobs into the store, folds each gate's units
and then the gates by the tier's `Gate — Required` rules, and moves the check runs: queued on receipt, in_progress on
the first unit, completed on the last. A grade's state is the hash at `agentihooks-ci:grade:<run>`, a field per key and
per unit, so a save writes only the fields that changed.

A newer head of a lane drops the older head's pending units, carries its leased and finished jobs and cancels its
checks, but a push to dev waits until the grade of the one before it ends, which loses every pending unit once it is 30
minutes old; a push grade of a tree a merge group grade passed carries that grade's gates. A head or lane the control
routes marked hotfix grades in the hotfix class, and a paused class holds its heads but the excepted ones until resume.
A plant head grades in the pull request class on its merge base with dev, resolved at intake once its actor is trusted.
`agentihooks ci-lab-scheduler` runs the service: the lease API with its control routes, capacity and a commit's grades
on the scheduler port, metrics on the metrics port, both from one load, and one pass every interval.
"""

import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from threading import Lock, Thread
from typing import Any, Protocol, cast
from urllib.parse import urlsplit
from uuid import uuid4

import jsonschema
import yaml

from hooks.secrets import redact
from scripts import ci_select, dep_manifest
from scripts.ci_lab import (
    admission,
    caches,
    contract,
    control,
    evidence,
    expand_tests,
    failure_logs,
    flakes,
    gate_times,
    git_auth,
    github_gate,
    grade_coverage,
    grade_expiry,
    head_bases,
    head_index,
    head_order,
    head_steps,
    interaction,
    keep_times,
    lab_inputs,
    lease_api,
    loads,
    manifest_cache,
    memory_sink,
    merged_retirement,
    merges,
    metrics,
    mutation_build,
    old_grades,
    open_pulls,
    pass_times,
    reach,
    reconciliation,
    ref_listing,
    refused_posts,
    release_gate,
    removed_steps,
    rerun_rows,
    retired_checks,
    service,
    shadow,
    shadow_report,
    stale_heads,
    static_exclusions,
    unbuilt,
    unexpanded,
    unit_limits,
    unit_reports,
    verdict_bus,
)
from scripts.ci_lab.beside import Beside
from scripts.ci_lab.capacity import Load
from scripts.ci_lab.checks import GATE_REQUIRED, Checks, MoveRefused, Output, PostInvalid, PostRefused, Token
from scripts.ci_lab.delivery import CLASSES, DELIVERY, authoritative_gates, lab_block, load_runtime
from scripts.ci_lab.digests import GradeInputs, StaticInputs, Toolchain, digest, grade_key, static_key
from scripts.ci_lab.grade_hash import StoredGrade, closed_fields, grade_document, grade_fields
from scripts.ci_lab.grade_state import Flags, Plan, Slot, State
from scripts.ci_lab.inbox import BATCH, FETCH_MS, BusInbox, Head, Inbox
from scripts.ci_lab.intake import RECONCILE, GradeRequest, admit, named, served, serves
from scripts.ci_lab.leases import Leases, ReapHold, release, solo
from scripts.ci_lab.lists_ahead import Ahead, settled
from scripts.ci_lab.manifest_cache import NOTES, Bases, Note, Notes, keep_manifests, located, packed, shared_values
from scripts.ci_lab.manifests import (
    Background,
    Fetcher,
    FetchPending,
    FetchUnanswered,
    Nearest,
    Search,
    load,
    parsed,
)
from scripts.ci_lab.measured_times import CutTimes, MeasuredTimes
from scripts.ci_lab.merges import no_merges, unasked
from scripts.ci_lab.objects import Objects, S3Objects, Uploads, flakes_path, manifest_folder, unit_path, upload_path
from scripts.ci_lab.outcomes import (
    DROPPED,
    FAILED,
    MISSING_MANIFEST,
    PASSED,
    UNGRADED,
    UNSTORED,
    missing_manifests,
    unmerged,
)
from scripts.ci_lab.pods import OwnImage, Pods, pod_images, unmanaged, worker_pods
from scripts.ci_lab.queue import RETENTION_MS, Job, Places, Queue, charged
from scripts.ci_lab.queue_steps import place
from scripts.ci_lab.remote.post_receive import GRADE_REFS
from scripts.ci_lab.requirements import job_of
from scripts.ci_lab.retry import Policy, UnitResult, decide, policy
from scripts.ci_lab.sources import kept_in
from scripts.ci_lab.static_gates import REGISTRY, WORKFLOW, discover, gate_commit_ids, within
from scripts.ci_lab.store import PREFIX, Store, Verdict
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.waiting_heads import WAITING, YIELDING_TIERS, let_go, limit_end, limit_of, unanswered, unhold_notice
from scripts.ci_lab.webhooks import CLOSED, DEV_REF, HeadEvent
from scripts.ci_lab.worker_image import IMAGE, keyed, shared
from scripts.ci_lab.worktrees import START_FETCH_TIMEOUT_S, Lab, Mirror, answered, lab
from scripts.ci_runner_trust import ACTORS, validate_actors
from scripts.events.bus import Consumer
from scripts.events.lab_names import LAB_CONSUMER, LAB_SUBJECT
from scripts.github_app import GitAuthRefused, GitHubAppAuth
from scripts.swarm import redis_grace
from scripts.swarm_ledger.repository import heap

__all__ = [
    "BATCH",
    "FETCH_MS",
    "GRADES",
    "ORIGINS",
    "BusInbox",
    "Flags",
    "Head",
    "MirrorExpander",
    "Plan",
    "Ports",
    "READY_MS",
    "RECORDS",
    "REFRESH_MS",
    "REVISIONS",
    "Scheduler",
    "Settings",
    "StoredManifests",
    "UNIT_ESTIMATE_S",
    "Unmerged",
    "authoritative_gates",
    "build",
    "fold",
    "frame",
    "keep_manifests",
    "listen",
    "main",
    "no_merges",
    "serve",
    "stage_grade",
    "storage",
    "stored_manifest",
    "summary",
    "unasked",
]

GRADES = f"{PREFIX}grade:"
LIVE = f"{PREFIX}grades"
REVISIONS = f"{PREFIX}revisions"
RECORDS = f"{PREFIX}records"
LANES = f"{PREFIX}lane:"
TREES = f"{PREFIX}tree:"
ORIGINS = f"{PREFIX}origins"
RECONCILED = f"{PREFIX}reconciled:"
MERGE_GROUPS = "refs/heads/gh-readonly-queue/*"
CARRYING = ("refs/heads/*", "refs/pull/*/head")
GROUPS_TIMEOUT_S = 30.0
FETCH_TIMEOUT_S = 60.0
NEUTRAL = "neutral"
FINISHED = frozenset({"done", "lost"})
REAPED = {"pending": contract.UNITS_REDELIVERED_TOTAL, "lost": contract.UNITS_LOST_TOTAL}
REQUIRED = "required"
EVENTS = ("pull_request", "pull_request", "merge_group", "push", "workflow_dispatch")
GRADED_EVENTS = frozenset({"merge_group", "pull_request"})
QUEUE_REQUIRED = ("select", "split", "shard-check", "test-count", "collect", "coverage-ratchet")
PULL_REQUIRED = (
    "select",
    "collect",
    "test-count",
    "lint",
    "lint-actions",
    "type-gate",
    "docs",
    "semgrep",
    "sonar",
    "writer-lock",
)
SCOPED = {"full": ("split", "unit", "shard-check"), "selected": ("unit-selected",)}
SCOPES = frozenset({"full", "selected", "none"})
UNIT_JOBS = ("unit", "unit-lost", "unit-rerun")
UNIT_ROWS = frozenset(
    {("success", "skipped", "skipped"), ("failure", "success", "success"), ("cancelled", "success", "success")}
)
FAIL_FAST = "queue-fail-fast"
FAIL_FAST_RESULTS = frozenset({"success", "failure", "cancelled"})
MUTATION_JOBS = frozenset({"mutation", "mutation-plan", "mutation-stats"})
STATS_JOB = "mutation-stats"
MUTANT_JOB = "mutation"
PULL_MUTATION = ("mutation-plan", STATS_JOB, MUTANT_JOB)
MUTATION_KINDS = frozenset({"stats", "mutant"})
MANIFEST_KINDS = (expand_tests.KIND, "mutant")
MUTATION_BUILD_ERRORS = (subprocess.CalledProcessError, ValueError, KeyError, SyntaxError)
HOLD_ERRORS = (FetchUnanswered, subprocess.TimeoutExpired)
ALWAYS_SKIPPABLE = frozenset({"unit-lost", "unit-rerun", "queue-baseline", "unit-selected"})
PUSH_SKIPPABLE = frozenset({"type-gate", "lint", "lint-actions", "semgrep", "test-count", "collect"})
STATIC = "static"
DURATIONS = ".test_durations"
DEV = "dev"
DURABLE, SUBJECT = LAB_CONSUMER, LAB_SUBJECT
QUIET_MS = 30_000
STARTS_PER_PASS = 8
LOOKED_AT_PER_PASS = 24
REWRITTEN = 900
UNANSWERED_FETCHES = 10
UNMERGED_TRIES = 4
CUT_SHORT_STARTS = 5
POST_HOLD_MS = 60_000
OLD_GRADE_CLOSES = 4
INTERVAL_S = 2.0
LEASE_TTL_MS = 120_000
LEASE_POLL_MS = 500
SWITCH_INTERVAL_S = 0.0005
LEASE_STORE_LIMITS: dict[str, Any] = {"connect_timeout": 5, "read_timeout": 5, "retries": {"total_max_attempts": 1}}
UNIT_ESTIMATE_S = 60.0
READY_MS = 2 * lease_api.MAX_WAIT_MS
REFRESH_MS = 15_000
MINIO_ENDPOINT = f"{contract.MINIO_PREFIX}ENDPOINT"
MINIO_BUCKET = f"{contract.MINIO_PREFIX}BUCKET"
MINIO_ACCESS_KEY = f"{contract.MINIO_PREFIX}ACCESS_KEY"
MINIO_SECRET_KEY = f"{contract.MINIO_PREFIX}SECRET_KEY"
MIRROR_STORE = "CI_LAB_MIRROR_STORE"
REPOSITORY = "CI_LAB_REPOSITORY"
REINDEX_ON_START = "CI_LAB_REINDEX_ON_START"
REDIS_GRACE = "CI_LAB_REDIS_GRACE_S"
GITHUB_APP_SETTINGS = ("GITHUB_APP_ID", "GITHUB_APP_INSTALLATION_ID", "GITHUB_APP_PRIVATE_KEY")

Needs = Mapping[str, Mapping[str, Any]]
Manifests = Callable[[str, Sequence[str]], dict[str, Any] | None]
Verdicts = Callable[[str, str], Verdict | None]
UNPACK = cast("Callable[[dict[str, Any]], dict[str, Any]]", dep_manifest.unpack)


def _alternative(value: Any, default: Any) -> Any:
    """Return jq's `value // default`: the default when the value is null or false."""
    return default if value is None or value is False else value


def _result(needs: Needs, job: str) -> Any:
    """Return a job's result, null when the job or its result is absent."""
    return (needs.get(job) or {}).get("result")


def _outputs(needs: Needs, job: str) -> Mapping[str, Any]:
    """Return a job's outputs, empty when the job or its outputs are absent."""
    return _alternative((needs.get(job) or {}).get("outputs"), {})


def _forwarded(needs: Needs) -> dict[str, Mapping[str, Any]]:
    """Count skipped mutation stats as success when the mutation plan forwarded them."""
    jobs = dict(needs)
    forwarded = (
        _result(needs, "mutation-plan") == "success" and _outputs(needs, "mutation-plan").get("forwarded") == "true"
    )
    if forwarded and _result(needs, "mutation-stats") == "skipped":
        jobs["mutation-stats"] = {**needs["mutation-stats"], "result": "success"}
    return jobs


def _authoritative(verdict: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the lab verdict job's authoritative gates, or None when they are not one JSON object."""
    raw = _alternative(_alternative(verdict.get("outputs"), {}).get("authoritative"), "")
    if raw == "":
        return {}
    if not isinstance(raw, str):
        return None
    try:
        gates = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return cast(dict[str, Any], gates) if isinstance(gates, dict) else None  # pragma: no mutate


def _lab(event: str, needs: Needs) -> dict[str, Mapping[str, Any]] | None:
    """Return the needs without the lab verdict job, its authoritative results taken on a pull request, or None when
    that job failed or published no authoritative object."""
    verdict = _alternative(needs.get("lab-verdict"), {"result": "success"})
    authoritative = _authoritative(verdict)
    result = verdict.get("result")
    if authoritative is None or (result != "success" and (event == "pull_request" or result != "skipped")):
        return None
    jobs = {job: record for job, record in needs.items() if job != "lab-verdict"}
    if event != "pull_request":
        return jobs
    outputs = _alternative(verdict.get("outputs"), {})
    for job, record in jobs.items():
        lab = _alternative(outputs.get(f"lab_{job}"), "")
        if authoritative.get(job) is True and lab != "":
            jobs[job] = {**(record or {}), "result": lab}
    return jobs


def _required(event: str, jobs: Needs, flags: Flags) -> list[str]:
    """Return the jobs a merge group or pull request run requires to succeed."""
    if event == "merge_group":
        return list(QUEUE_REQUIRED)
    select = _outputs(jobs, "select")
    required = [job for job in PULL_REQUIRED if not (job == "sonar" and select.get("sonar") == "skip")]
    required += SCOPED.get(str(select.get("scope")), ())
    if flags.mutation == "true":
        required += ["mutation-plan", "mutation-stats"] + ([] if flags.inline == "true" else ["mutation"])
    return required


def _admitted(event: str, jobs: Needs, flags: Flags) -> bool:
    """Whether the run shape fits its event: a queue run's fail fast watcher and unit rows, a pull request's scope."""
    if event == "merge_group":
        return FAIL_FAST in jobs and tuple(_result(jobs, job) for job in UNIT_JOBS) in UNIT_ROWS
    return flags.mutation in ("true", "false") and _outputs(jobs, "select").get("scope") in SCOPES


def _entry(event: str, job: str, record: Mapping[str, Any] | None, required: Sequence[str]) -> bool:
    """Whether one job of a merge group or pull request run ended as the rules allow."""
    result = (record or {}).get("result")
    if job in required:
        return result == "success"
    if event == "merge_group" and job == FAIL_FAST:
        failed = _alternative(_alternative((record or {}).get("outputs"), {}).get("failed"), "")
        return result in FAIL_FAST_RESULTS and failed == ""
    if event == "merge_group" and job in UNIT_JOBS:
        return True
    return result == "skipped"


def _gated(event: str, jobs: Needs, flags: Flags) -> bool:
    """Apply the merge group and pull request rules: required jobs succeed and every other job is skipped."""
    required = _required(event, jobs, flags)
    if not _admitted(event, jobs, flags) or not all(_result(jobs, job) == "success" for job in required):
        return False
    return all(_entry(event, job, record, required) for job, record in jobs.items())


def _skippable(event: str, flags: Flags) -> frozenset[str]:
    """Return the jobs a push or dispatch run may skip under the flags."""
    skips = set(ALWAYS_SKIPPABLE)
    if event == "push":
        skips |= PUSH_SKIPPABLE
    if flags.mutation == "false":
        skips |= MUTATION_JOBS
    if flags.inline == "true":
        skips.add("mutation")
    if flags.kind == "false":
        skips.add("helm-kind")
    return frozenset(skips)


def _pushed(event: str, jobs: Needs, flags: Flags) -> bool:
    """Apply the push and dispatch rules: no reused queue result, and every job succeeds or may be skipped."""
    skips = _skippable(event, flags)
    passing = (_result(jobs, job) == "success" or (_result(jobs, job) == "skipped" and job in skips) for job in jobs)
    return flags.reused != "true" and all(passing)


def fold(event: str, needs: Needs, flags: Flags) -> bool:
    """Return whether `Gate — Required` passes: the rules of its step in the test workflow over one run's needs."""
    if _result(needs, "select") in ("failure", "cancelled"):
        return False
    jobs = _lab(event, _forwarded(needs))
    if jobs is None:
        return False
    if event in GRADED_EVENTS:
        return _gated(event, jobs, flags)
    return _pushed(event, jobs, flags)


class Expander(head_bases.Bases, Protocol):
    """What expands a grade request into units, bases a plant or gate head and says whether a node mirror can hold a
    head."""

    def expand(self, request: GradeRequest) -> Plan:
        """Return the plan of one grade request."""
        ...

    def carried(self, repo: str, head: str) -> bool:
        """Return whether a ref the repository lists names the head, told without the mirror."""
        ...

    def reachable(self, repo: str, head: str) -> bool:
        """Return whether a ref every node mirror fetches reaches the head."""
        ...

    def dev_reaches(self, repo: str, head: str) -> bool:
        """Return whether the repository's dev branch head descends from the head."""
        ...

    def groups(self, repo: str) -> frozenset[str]:
        """Return the head of every merge group ref the repository lists; git fails when it cannot list them in
        time."""
        ...


class Poster(Protocol):
    """Where check runs go: `Checks.post`, seeded by `Checks.seed` with the check runs a grade already holds."""

    def seed(self, head: str, gate: str, run: str, run_id: int, status: str, shadow: bool) -> None:
        """Remember a check run posted before this poster existed, so its next post advances it in place."""
        ...

    def forget(self, head: str, gate: str, run: str, shadow: bool) -> None:
        """Drop what is remembered of a check run the grade holds no id of, so its next post creates it."""
        ...

    def post(self, head: str, gate: str, status: str, conclusion: str | None, output: Output, shadow: bool) -> int:
        """Create or advance one check run and return its id."""
        ...


class Relaying(Protocol):
    """What the service ticks after each pass: `relay.Relay.tick`."""

    def tick(self) -> list[str]:
        """Relay what the closed grades answer and return the actions taken."""
        ...


@dataclass(frozen=True)
class Ports:
    """The scheduler's outside world: heads in, plans, check runs out per repository, the heads marked hotfix, the
    worker pods whose deletion cost follows their leases, the test merge GitHub built for a pull request, when the
    service holds one, the git bundle of a graded commit a worker asks for, when the service holds one, the
    listing that tells which of the heads named a repository still wants graded, when the service holds one, which
    raises an OSError when it cannot tell, the ask for a pull request's test merge ahead of its read, which answers
    nothing, the reader of a repository's open pull requests and their commit dates, when the service holds one, that a
    reconciliation lists to take in a head no webhook event reached the lab with, and the reader of what the node
    cache loads for a refused head, when the service holds one."""

    inbox: Inbox
    expander: Expander
    checks: Callable[[str], Poster]
    hotfixes: Callable[[], frozenset[str]]
    pods: Pods = unmanaged
    wanted: Callable[[str, frozenset[str]], frozenset[str]] | None = None
    merges: Callable[[str, int, str], tuple[str, str] | None] = no_merges
    bundle: Callable[[str], bytes | None] | None = None
    ahead: Callable[[str, int, str], None] = unasked
    open_pulls: reconciliation.Reader | None = None
    packages: Callable[[str, str, str, Sequence[str]], loads.Caches] | None = None
    gate_results: Callable[[str, str, tuple[str, ...]], dict[str, str] | None] | None = None


@dataclass(frozen=True)
class Settings:
    """The trusted actors, the quiet window of a lane, the retries of a lost unit, the served repositories by slug,
    how long a settled job's record outlives its settling and the address check runs link stored reports at; with no
    set of served repositories every repository is served."""

    trusted: frozenset[str]
    quiet_ms: int = QUIET_MS
    retries: Policy = Policy()
    served: frozenset[str] | None = None
    retention_ms: int = RETENTION_MS
    reports: str = ""


def stored_grade(client: Any, key: str) -> StoredGrade | None:
    """Return the grade stored at key as the store holds it: its hash fields, a JSON string written whole, which answers
    HGETALL with a wrong type error and is read with GET, or None for no grade; any other error is raised."""
    from scripts.storage.errors import StoreRefused

    try:
        return client.hgetall(key) or None
    except StoreRefused as error:
        if not str(error).startswith("WRONGTYPE"):
            raise
        return client.get(key)


def stage_fields(pipe: Any, key: str, stored: StoredGrade | None, fields: Mapping[str, str]) -> None:
    """Queue the writes that leave key holding exactly fields: the fields whose value differs from the stored one and
    the removal of stored fields no longer held, or, for a grade stored as one JSON string and for one with more than
    REWRITTEN such fields, its deletion and every field. A transaction on NATS may change 1,000 records and may write
    a new value of any size."""
    held = stored if isinstance(stored, Mapping) else dict[str, str]()
    changed = {name: value for name, value in fields.items() if held.get(name) != value}
    gone = [name for name in held if name not in fields]
    if isinstance(stored, str | bytes) or held and len(changed) + len(gone) > REWRITTEN:
        pipe.delete(key)
        changed, gone = dict(fields), []
    keep_times.sized(held, changed, gone)
    if changed:
        pipe.hset(key, mapping=changed)
    if gone:
        pipe.hdel(key, *gone)


def _parse(raw: StoredGrade) -> State:
    """Read a stored grade state, its hash fields or a JSON string written whole, without the batch manifest a slot
    stored before manifests moved to the object store."""
    data = grade_document(raw)
    data["flags"] = Flags(**data["flags"])
    if "required" not in data:
        data["required"] = (
            [gate for gate in data["gates"] if gate not in (FAIL_FAST, *UNIT_JOBS)]
            if data["tier"] < Priority.PROMOTION
            else []
        )
    for slot in data["units"].values():
        slot.pop("manifest", None)
    data["units"] = {ref: Slot(**slot) for ref, slot in data["units"].items()}
    return State(**data)


parse_grade = _parse


@dataclass(frozen=True)
class _Demand:
    tier: int
    hits: int
    jobs: tuple[str, ...]


def _grade_demand(raw: StoredGrade) -> _Demand:
    state = _parse(raw)
    jobs = tuple(slot.job for slot in state.units.values() if slot.job)
    return _Demand(state.tier, len(state.units) - len(jobs), jobs)


def _record_demand(record: str | bytes) -> tuple[str, _Demand]:
    """Read a stored demand record: the revision it was written at, then its grade's tier, the units the verdict store
    answered and the queue jobs of the rest."""
    data = json.loads(record)
    return str(data["revision"]), _Demand(data["tier"], data["hits"], tuple(data["jobs"]))


def _records(client: Any, runs: Sequence[str]) -> list[str | None]:
    """Return each run's stored demand record, or None for a run with none, read with one HMGET per run in a pipeline
    that opens no transaction."""
    pipe = client.pipeline(transaction=False)
    for run in runs:
        pipe.hmget(RECORDS, run)
    return [record for (record,) in pipe.execute()]


def _document(client: Any, run: str) -> StoredGrade | None:
    """Return a grade's stored state, its hash fields or a JSON string written whole, or None for a run with none."""
    return stored_grade(client, GRADES + run)


def stage_grade(pipe: Any, document: dict[str, Any], reader: Any = None) -> int | None:
    """Queue, on a pipeline watching the grade's key, one transaction storing the grade document as the fields of
    grade_fields, or of closed_fields once it is closed, writing only those that differ from the fields the key holds,
    and, while the grade is live, its next revision and the demand record of that revision, or for a closed grade the
    removal of both and the closed grade expiry, and return the revision it stores, None for a closed grade. A reader
    reads the stored grade in place of the pipeline, which reads all of it again while it watches; the read begins after
    the watch, so a grade it finds changed since fails the transaction."""
    run = document["run"]
    keep_times.tried()
    stored = stored_grade(pipe if reader is None else reader, GRADES + run)
    revision = None if document.get("conclusion") else int(pipe.hget(REVISIONS, run) or 0) + 1
    keep_times.lap("read")
    pipe.multi()
    fields = closed_fields(document) if revision is None else grade_fields(document)
    stage_fields(pipe, GRADES + run, stored, fields)
    keep_times.lap("fields")
    if revision is None:
        pipe.hdel(REVISIONS, run)
        pipe.hdel(RECORDS, run)
        pipe.expire(GRADES + run, grade_expiry.CLOSED_S)
        return
    jobs = [slot["job"] for slot in document["units"].values() if slot.get("job")]
    hits = len(document["units"]) - len(jobs)
    pipe.hincrby(REVISIONS, run)
    pipe.hset(RECORDS, run, json.dumps({"revision": revision, "tier": document["tier"], "hits": hits, "jobs": jobs}))
    return revision


def _evidence(state: State) -> evidence.GradeEvidence:
    """Return a closed grade's evidence: its inputs, keyed on its graded commit when it has one, and each of its
    units with the grade run that used its verdict."""
    inputs = GradeInputs(state.repo, state.head, state.base, CLASSES[state.tier], state.grader, state.graded_commit)
    units = tuple(evidence.GradeUnit(slot.kind, slot.key, state.run) for slot in state.units.values())
    return evidence.GradeEvidence(state.run, inputs, units)


grade_evidence = _evidence


def _request(data: Mapping[str, Any]) -> GradeRequest:
    """Read a held grade request."""
    return GradeRequest(
        repo=str(data["repo"]),
        head=str(data["head"]),
        base=str(data["base"]),
        tier=Priority(data["tier"]),
        actor=str(data["actor"]),
        bypass_negative=bool(data["bypass_negative"]),
        plant=bool(data.get("plant", False)),
        pull_number=int(data.get("pull_number", 0)),
        promotion=str(data.get("promotion", "")),
        gate=bool(data.get("gate", False)),
        asked_ms=int(data.get("asked_ms", 0)),
        named_base=str(data.get("named_base", "")),
    )


def _origin(tier: int, repo: str, head: str, ref: str) -> str:
    """Return the origin of a live grade as its stored document: its class, repository, head and grade ref."""
    return json.dumps({"tier": tier, "repo": repo, "head": head, "ref": ref})


def _urgency(entry: tuple[str, str]) -> tuple[int, bool, int, str]:
    """Return a waiting head's place in release order: its class, a gate head or a promotion first, when it began
    waiting, its lane."""
    held = json.loads(entry[1])
    request = held["request"]
    return request["tier"], not (request.get("gate") or request.get("promotion")), held["since"], entry[0]


def _solo_first(slots: Iterable[Slot]) -> list[Slot]:
    """Return the units of a grade with the solo ones first, the units a worker runs one of at a time, each group
    in the order given."""
    return sorted(slots, key=lambda slot: not solo(Unit(slot.kind, slot.key, tuple(slot.members))))


def job_id(head: str, unit: Unit) -> str:
    """Return the queue job of a unit on a head."""
    return f"{head}:{unit.kind}:{unit.key}"


def _spare(tier: int, kind: str) -> bool:
    """Whether a unit of a grade of the tier takes only capacity no authoritative unit waits for: a mutation unit of a
    hotfix or pull request grade, which queues behind every unit of a merge group or dev push and loads as backfill."""
    return tier < Priority.QUEUE and kind in MUTATION_KINDS


def _rank(job: str, tier: int) -> int:
    """Return the class a grade of the tier queues a job in: backfill for a spare unit, the tier's class otherwise."""
    return int(Priority.BACKFILL) if _spare(tier, job.split(":")[1]) else tier


def _soonest(job: Job, ranks: Mapping[str, set[int]]) -> int:
    """Return the class a job runs again in: the one that leases first of those needing it, its own keeping its lead,
    or its own when none does."""

    def leases(rank: int) -> tuple[int, bool]:
        return place(rank, job.lag if rank == job.rank else 0)

    return min(ranks.get(job.id, ()), key=leases, default=job.rank)


def _load_class(job: str, tier: int) -> str:
    """Return the class a queue job loads under, given the most urgent tier of the live grades holding it: backfill
    for a spare unit, so it raises neither the pull request wait nor the slots the worker autoscaler wants, and the
    tier's class otherwise."""
    return CLASSES[_rank(job, tier)]


def _verdict(slots: Sequence[Slot]) -> str | None:
    """Return a gate's conclusion once every slot is final, else None: success when every unit passed, failure when
    a unit failed, and neutral when the only units without a pass ended without a verdict."""
    if not all(slot.outcome for slot in slots):
        return None
    if all(slot.outcome == PASSED for slot in slots):
        return "success"
    return NEUTRAL if all(slot.outcome == PASSED or slot.outcome in UNGRADED for slot in slots) else "failure"


def _target(state: State, refs: Sequence[str]) -> tuple[str, str | None]:
    """Return the status and conclusion a check over the refs should show."""
    slots = [state.units[ref] for ref in refs]
    if state.superseded:
        return "completed", "cancelled"
    verdict = _verdict(slots)
    if verdict is not None:
        return "completed", verdict
    if any(slot.job and (slot.started or slot.outcome) for slot in slots):
        return "in_progress", None
    return "queued", None


def _needs(state: State) -> dict[str, dict[str, Any]]:
    """Return the grade as the needs of a run: each gate's result and the jobs the tier skips, with their outputs."""
    results: dict[str, str | None] = {job: "skipped" for job in state.skipped}
    results.update({gate: _verdict([state.units[ref] for ref in refs]) for gate, refs in state.gates.items()})
    return {job: {"result": result, "outputs": dict(state.outputs.get(job, {}))} for job, result in results.items()}


def _scope(state: State) -> str:
    return state.outputs.get("select", {}).get("scope", "none")


def _concluded(state: State) -> str:
    """Return the required check's conclusion over the grade's gates by its tier's rules: success when they pass,
    neutral when they would pass had each neutral gate passed, and failure otherwise."""
    event, needs = EVENTS[state.tier], _needs(state)
    if fold(event, needs, state.flags):
        return "success"
    granted = {
        gate: {**record, "result": "success"} if record["result"] == NEUTRAL else record
        for gate, record in needs.items()
    }
    return NEUTRAL if fold(event, granted, state.flags) else "failure"


def _checks(state: State) -> dict[str, tuple[str, str | None]]:
    """Return each check run's target: one per gate with units, one skipped per authoritative gate the grade runs no
    unit of, and the required check folding the gates."""
    if not state.superseded and state.required != list(_frame_required(state.tier, _scope(state))):
        return {}
    targets = {gate: _target(state, refs) for gate, refs in state.gates.items() if refs}
    targets.update(dict.fromkeys(state.idle, ("completed", "skipped")))
    status, conclusion = _target(state, list(state.units))
    if status == "completed" and not state.superseded:
        conclusion = _concluded(state)
    external = state.outputs.get(github_gate.OUTPUT)
    if status == "completed" and external and not state.superseded:
        result = github_gate.conclusion(external)
        if result is None:
            status, conclusion = "in_progress", None
        elif result != "success":
            conclusion = "failure"
    targets[REQUIRED] = (status, conclusion)
    return targets


def _moved(state: State) -> list[tuple[str, str, str | None]]:
    """Return each check run whose target moved since its last post; a completed check run, posted or refused for
    good, never moves again."""
    return [
        (check, status, conclusion)
        for check, (status, conclusion) in _checks(state).items()
        if check not in state.refused_checks
        and (posted := state.posted.get(check)) != [status, conclusion]
        and (posted is None or posted[0] != "completed")
    ]


@dataclass(frozen=True)
class _Quiet:
    """What can move a live grade without its document, taken at the revision it was read or stored at: its tier and
    repository, whether a slot waits for the budget, the jobs of its open slots not yet started and started, whether a
    check run target moved, whether it records posts for the relay, its post hold and whether every slot is final; and
    whether a push that named no branch asked for it."""

    revision: int
    tier: int
    repo: str
    held: bool
    waiting: tuple[str, ...]
    started: tuple[str, ...]
    moved: bool
    relayed: bool
    hold: int
    final: bool
    required: tuple[str, ...]
    scope: str
    branchless: bool


def _quiet(state: State, revision: int) -> _Quiet:
    """Return what can move a grade without its document, at the revision it was read or stored at."""
    slots = state.units.values()
    open_slots = [slot for slot in slots if slot.job and not slot.outcome and not slot.held]
    return _Quiet(
        revision=revision,
        tier=state.tier,
        repo=state.repo,
        held=any(slot.held for slot in slots),
        waiting=tuple(slot.job for slot in open_slots if not slot.started),
        started=tuple(slot.job for slot in open_slots if slot.started),
        moved=bool(_moved(state)),
        relayed=state.ref.startswith(GRADE_REFS),
        hold=state.hold,
        final=all(slot.outcome for slot in slots),
        required=tuple(state.required),
        scope=_scope(state),
        branchless=stale_heads.branchless(state.tier, state.lane, state.head, state.ref),
    )


def _revision(revisions: Mapping[str, str], run: str) -> int:
    """Return a live grade's stored revision, a missing one reading as 0."""
    return int(revisions.get(run, 0))


def _still(quiet: _Quiet, now_ms: int, repo_hold: int) -> bool:
    """Return whether advancing a grade whose open jobs stand where it left them would change nothing: either a moved
    check run waits out its hold or nothing moved and the grade cannot close."""
    if quiet.required != _frame_required(quiet.tier, quiet.scope):
        return False
    if quiet.moved:
        return not quiet.relayed and now_ms < max(quiet.hold, repo_hold)
    return not quiet.final


def _slug(repo: str) -> str:
    """Return owner/name of a repository URL."""
    return urlsplit(repo).path.removeprefix("/")


repository_slug = _slug


def summary(state: State, objects: Objects | None = None) -> dict[str, Any]:
    """Return a grade as GET /grades/<sha> shows it: what it grades, its class and lane, how many of its units are
    final, its conclusion once it closed, each check run's last post, and, for a pull request grade that resolved
    the test merge GitHub built for it or gave up waiting for one, the graded commit or the fallback flag; every
    other grade carries neither key, as it did before either existed. A grade with a completed check run GitHub
    answered as invalid carries each such check's conclusion and refusal text. Secrets in an error or a refusal text
    are redacted."""
    checks = {
        check: {"status": status, "conclusion": conclusion} for check, (status, conclusion) in state.posted.items()
    }
    refused = {
        check: {name: redact(text, mode="strict") for name, text in refusal.items()}
        for check, refusal in state.refused_checks.items()
    }
    return {
        "run": state.run,
        "repo": state.repo,
        "head": state.head,
        "base": state.base,
        "class": CLASSES[state.tier],
        "lane": state.lane,
        "tree": state.tree,
        "grader": state.grader,
        "conclusion": state.conclusion or None,
        "superseded": state.superseded,
        "units": {"total": len(state.units), "final": sum(1 for slot in state.units.values() if slot.outcome)},
        "checks": checks,
        **({"graded_commit": state.graded_commit} if state.graded_commit else {}),
        **({"merge_fallback": True} if state.merge_fallback else {}),
        **({"error": redact(state.error, mode="strict")} if state.error else {}),
        **({"refusal": state.refusal} if state.refusal else {}),
        **({"refused_checks": refused} if refused else {}),
        **({"timing": state.timing} if state.timing else {}),
        **(grade_coverage.fields(state, objects) if objects is not None else {}),
    }


def _give_back(started: int) -> None:
    """Give the memory the started heads of a pass freed back to the system, which the C library keeps otherwise."""
    if started:
        with pass_times.part("memory given back"):
            heap.release()


class Unmerged(ValueError):
    """GitHub has resolved no merge of a pull request with its head as that merge's second parent, yet."""


class Scheduler:
    """The lab's grading over its store state, verdict store, object store and ports."""

    def __init__(self, client: Any, objects: Objects, ports: Ports, settings: Settings) -> None:
        self.client = client
        self.objects = objects
        self.store = Store(client, objects)
        self.times = MeasuredTimes(objects)
        self.ports = ports
        self.settings = settings
        self.registry = metrics.Registry(REAPED.values())
        self.queue = Queue(client, observed_wait=partial(metrics.observe_wait, self.registry))
        self.held: defaultdict[str, int] = defaultdict(int)
        self._demand_cache: dict[str, tuple[str, _Demand]] = {}
        self._quiets: dict[str, _Quiet] = {}
        self._expiry = grade_expiry.Backfill(client, objects, GRADES, LIVE)
        self._heads = head_index.HeadIndex(client, LIVE, ORIGINS)
        self.reconciliation = reconciliation.Reconciliation()
        self._reached: set[tuple[str, str]] = set()
        self._deferred = False
        self.reap_hold = ReapHold()
        self.image: Callable[[], str] = str
        self.builds = mutation_build.Builds()
        self.reach = reach.Reach()
        self.lists_ahead = Ahead()
        self.counting: Beside | None = None
        self._old = old_grades.Sweep(
            old_grades.Ports(
                self,
                self._origins,
                lambda: {run for run, quiet in self._quiets.items() if quiet.branchless},
                self._drop_pending,
                self._forget,
            )
        )

    def tick(self, now_ms: int) -> list[str]:
        """Run one pass: retire the merge group grades whose merge group was ejected, move the mutation units that waited
        before dev behind it, in the first pass alone, intake, end the pending mutation units of a dev grade a newer
        push waits behind, and every pending unit once it is old, release quiet lanes, reap expired leases, give a batch
        of the closed grades without an expiry theirs, refresh the live grade summaries, enqueue the held units the
        budget admits, then advance every live grade, counting each finished job in the most urgent tier of the live
        grades holding it, and last look at the next old grades until each was looked at once."""
        self._old.begin(partial(self.client.smembers, LIVE))
        retirement = merged_retirement.Ports(
            self, self._origins, self._dev_reaches, self._contributions, self._drop, self._forget
        )
        replayed = merged_retirement.replay(retirement)
        actions = [
            *self._retire_groups(),
            *self._defer(),
            *self._intake(now_ms),
            *merged_retirement.overtake(retirement, now_ms),
            *loads.due(self, now_ms),
            *self._release(now_ms),
            *merged_retirement.retire(retirement),
            *self._reap(now_ms),
            *self._expiry.step(),
        ]
        self._survey()
        actions.extend(self._admit(now_ms))
        tiers, _, _ = self._demand()
        with pass_times.part("places"):
            places = self.queue.places()
        with pass_times.part("live"):
            live = sorted(self.client.smembers(LIVE))
        for run in live:
            actions.extend(self._advance(run, tiers, places, now_ms))
        return [*replayed, *actions, *self._old.part()]

    @pass_times.step("defer")
    def _defer(self) -> list[str]:
        """Move the waiting mutation units of pull requests behind dev, once in the life of a scheduler. One that a live
        merge group or dev push grade needs too goes into the class of that grade."""
        if self._deferred:
            return []
        moved = self.queue.defer({job: min(ranks) for job, ranks in self._ranks().items()})
        self._deferred = True
        return [f"moved {len(moved)} waiting mutation units of pull requests behind dev"] if moved else []

    def _ranks(self) -> dict[str, set[int]]:
        """Return the classes of the live grades holding each queue job, a mutation unit of a hotfix or pull request
        grade counting in the backfill class."""
        ranks: defaultdict[str, set[int]] = defaultdict(set)
        for grade in self._contributions(sorted(self.client.smembers(LIVE))):
            for job in grade.jobs:
                ranks[job].add(_rank(job, grade.tier))
        return ranks

    def grade(self, run: str) -> State | None:
        """Return a grade's state, or None for an unknown run."""
        raw = stored_grade(self.client, GRADES + run)
        return None if raw is None else _parse(raw)

    def load(self, now_ms: int, *, prune_offers: bool = True) -> Load:
        """Return the queue and slots now: each pending job's estimate and slots and each leased job and its slots per
        the most urgent class of the live grades holding it, verdict cache use per class of those grades, the slots
        leased jobs take, the leased jobs of each kind past its limit and the age of its oldest, and the workers with the
        free slots they offered within the ready window; a leased job frees its slots in one estimate."""
        classes, hits, misses = self._demand()
        pending: dict[str, list[float]] = {}
        pending_slots: Counter[str] = Counter()
        for job, slots in self.queue.pending_slots().items():
            if job in classes:
                name = _load_class(job, classes[job])
                pending.setdefault(name, []).append(UNIT_ESTIMATE_S * slots)
                pending_slots[name] += slots
        running: Counter[str] = Counter()
        running_slots: Counter[str] = Counter()
        overdue: Counter[str] = Counter()
        busy = 0
        with pass_times.part("leased slots"):
            leased = self.queue.slots(self.queue.leased())
        for job, (slots, leased_ms) in leased.items():
            busy += slots
            kind = job.split(":")[1]
            overdue[kind] += unit_limits.overdue(kind, leased_ms, now_ms)
            if job in classes:
                name = _load_class(job, classes[job])
                running[name] += 1
                running_slots[name] += slots
        ready = now_ms - READY_MS
        with pass_times.part("offers"):
            if prune_offers:
                self.queue.prune(ready)
            offers = self.queue.offers(ready)
        return Load(
            pending,
            dict(running),
            busy + sum(free for free, _ in offers.values()),
            busy,
            cache_hits=dict(hits),
            cache_misses=dict(misses),
            frees_in=(UNIT_ESTIMATE_S,) * busy,
            running_slots=dict(running_slots),
            pending_slots=dict(pending_slots),
            workers_ready=len(offers),
            overdue=dict(+overdue),
            oldest=unit_limits.oldest(leased, now_ms),
            image=pass_times.step("own image")(self.image)(),
        )

    @pass_times.step("demand")
    def _demand(self) -> tuple[dict[str, int], Counter[str], Counter[str]]:
        """Return the most urgent tier of the live grades holding each queue job, and per class the live grades' units
        the verdict store answered and those it sent to the queue."""
        tiers: dict[str, int] = {}
        hits: Counter[str] = Counter()
        misses: Counter[str] = Counter()
        for contribution in self._contributions(sorted(self.client.smembers(LIVE))):
            name = CLASSES[contribution.tier]
            if contribution.hits:
                hits[name] += contribution.hits
            if contribution.jobs:
                misses[name] += len(contribution.jobs)
            for job in contribution.jobs:
                tiers[job] = min(tiers.get(job, contribution.tier), contribution.tier)
        return tiers, hits, misses

    def _contributions(self, live: list[str]) -> list[_Demand]:
        """Return each live run's demand contribution: the kept one while the stored revision is unchanged, else the
        one read again; keep those that carry a revision for the next build."""
        revisions = self.client.hgetall(REVISIONS)
        kept = {
            run: entry
            for run in live
            if (entry := self._demand_cache.get(run)) is not None and entry[0] == revisions.get(run)
        }
        recorded, parsed = self._read_demand([run for run in live if run not in kept])
        self._demand_cache = kept | recorded
        return [demand for _, demand in self._demand_cache.values()] + parsed

    def _read_demand(self, runs: list[str]) -> tuple[dict[str, tuple[str, _Demand]], list[_Demand]]:
        """Return the runs' demand read again: each stored demand record with the revision it carries, and the parsed
        grade document of each run without a record, which no later build reuses; a run with neither is left out."""
        recorded: dict[str, tuple[str, _Demand]] = {}
        parsed: list[_Demand] = []
        for run, record in zip(runs, _records(self.client, runs)):
            if record is not None:
                recorded[run] = _record_demand(record)
            elif (raw := _document(self.client, run)) is not None:
                parsed.append(_grade_demand(raw))
        return recorded, parsed

    def grades_of(self, head: str) -> list[dict[str, Any]]:
        """Return a commit's grades by run: live, closed, expired and the failed expansion no held request replaces."""
        prefix = evidence.head_prefix(head)
        marked = {key.removeprefix(prefix) for key in self.objects.keys(prefix)}
        live, waiting = self._heads.runs(head), self.client.hvals(WAITING)
        found = grade_expiry.answer(head, marked, live, self.grade, lambda state: summary(state, self.objects), waiting)
        return unexpanded.shown(head, found, waiting)

    def index_heads(self) -> None:
        """Index the live grades stored before the head index existed, so `grades_of` finds them."""
        self._heads.backfill(self._origins())

    def save(self, state: State) -> None:
        """Store a grade's state, so the next pass and the relay read it back, with a live grade's next revision and
        demand record in the same transaction, retried while another writer changes the grade."""
        self.client.transaction(partial(stage_grade, document=asdict(state)), GRADES + state.run)

    @pass_times.step("keep")
    def _keep(self, state: State) -> None:
        """Store a grade the pass changed, as save does, and keep a live grade's summary at the revision it stored; a
        closed grade's summary goes with the next survey, which keeps live grades only."""
        with keep_times.reported(state.run, len(state.units)):
            stage = partial(stage_grade, document=asdict(state), reader=self.client)
            keep_times.lap("document")
            revision = self.client.transaction(stage, GRADES + state.run, value_from_callable=True)
        if revision is not None:
            self._quiets[state.run] = _quiet(state, revision)

    def _drop(self, run: str) -> None:
        """Take a grade out of the live set and its head's, remove its revision and demand record and start its closed
        grade expiry in one transaction."""
        with self.client.pipeline() as pipe:
            self._heads.leave(pipe, run)
            pipe.hdel(REVISIONS, run)
            pipe.hdel(RECORDS, run)
            pipe.expire(GRADES + run, grade_expiry.CLOSED_S)
            pipe.execute()

    @pass_times.step("survey")
    def _survey(self) -> None:
        """Refresh the summary of every live grade that has a document, reading only a grade whose stored revision is
        not the one its summary was taken at, a missing revision reading as 0, and forget the summaries of grades no
        longer live."""
        runs = sorted(self.client.smembers(LIVE))
        pipe = self.client.pipeline(transaction=False)
        pipe.hgetall(REVISIONS)
        for run in runs:
            pipe.exists(GRADES + run)
        revisions, *present = pipe.execute()
        quiets: dict[str, _Quiet] = {}
        for run in (run for run, exists in zip(runs, present) if exists):
            revision = _revision(revisions, run)
            if (quiet := self._quiets.get(run)) is not None and quiet.revision == revision:
                quiets[run] = quiet
            elif (state := self.grade(run)) is not None:
                quiets[run] = _quiet(state, revision)
        self._quiets = quiets

    @pass_times.step("settled")
    def _settled(self, quiet: _Quiet, places: Places, now_ms: int) -> bool:
        """Return whether a summarised grade's open jobs, check runs and slots leave nothing to advance now."""
        still = _still(quiet, now_ms, self.held[quiet.repo])
        return still and self.queue.stand(quiet.waiting, quiet.started, places)

    @pass_times.step("intake")
    def _intake(self, now_ms: int) -> list[str]:
        reconciled, lines = self._reconcile(now_ms)
        heads = [*reconciled, *self.ports.inbox.heads()]
        fixes = self.ports.hotfixes() if heads else frozenset[str]()
        actions: list[str] = list(lines)
        for head in heads:
            if head.event.action == RECONCILE:
                actions.append(reconciliation.line(head.event))
            if not serves(self.settings.served, head.event.repo):
                actions.append(f"ignored {head.event.head}: {head.event.repo} is not a served repository")
                continue
            if head_order.late(self.client, head.event, head.lane):
                actions.append(head_order.left_out(head.event, head.lane))
                continue
            if head.event.action == CLOSED:
                actions.append(self._close(head.event, head.lane))
                head_order.taken(self.client, head.event, head.lane)
                continue
            request = admit(head.event, self.settings.trusted, head.lane, head.asked_ms or now_ms)
            if request is None:
                actions.append(f"untrusted {head.event.actor} head {head.event.head}")
                continue
            request, limit = head_bases.waiting(request, self.ports.expander, actions, now_ms)
            if request is None:
                reconciled = [taken for taken in reconciled if taken is not head]
                continue
            if head.lane in fixes or head.event.head in fixes:
                request = replace(request, tier=Priority.HOTFIX)
            if stale_heads.branchless(request.tier, head.lane, request.head, head.ref):
                actions.append(f"ignored {request.head}: a push that named no branch asks for no grade")
                continue
            actions.append(self._hold(request, head.lane, DEV_REF if request.gate else head.ref, now_ms, limit))
            head_order.taken(self.client, head.event, head.lane)
        self.ports.inbox.confirm()
        self._reconciled(reconciled, now_ms)
        return actions

    def _reconciled(self, reconciled: list[Head], now_ms: int) -> None:
        """Remember each head a reconciliation took in, once the pass has put them all through the intake, for as
        long as its commit can stay a candidate, so the lab reconciles a head once whatever becomes of it: a head the
        scheduler then refuses or retires keeps no waiting entry, grade or evidence marker. A pass that stops inside
        the intake remembers none, and its heads are taken in again, as is a plant whose base could not be resolved."""
        for head in reconciled:
            mark = f"{RECONCILED}{head.event.repo}|{reconciliation.known_as(head.event)}"
            self.client.set(mark, now_ms, px=reconciliation.FRESH_MS)

    @pass_times.step("reconcile")
    def _reconcile(self, now_ms: int) -> tuple[list[Head], list[str]]:
        """Return the heads a due reconciliation takes in and the lines it prints. A scheduler with no pull request
        reader or no served set reconciles nothing; the port is read on the pass, so a scheduler built with no ports
        builds."""
        reader, served = self.ports.open_pulls, self.settings.served
        if reader is None or served is None:
            return [], []
        events, lines = self.reconciliation.run(reader, now_ms, served, self._known)
        return [Head(event, event.lane or event.head) for event in events], lines

    def _known(self, repo: str, name: str) -> bool:
        """Return whether the lab already knows a head of a repository: a reconciliation took it in within the last
        day, a waiting entry holds it, or a grade other than a failed expansion of a grade ref names it. Of a gate head,
        named by its lane, only what the lab holds in that lane counts."""
        if self.client.exists(f"{RECONCILED}{repo}|{name}"):
            return True
        for raw in self.client.hvals(WAITING):
            waiting = json.loads(raw)
            if waiting["request"]["repo"] == repo and name in (waiting["request"]["head"], waiting["lane"]):
                return True
        head = name.removeprefix(reconciliation.GATE_LANE)
        grades = self.grades_of(head)
        return any(not grade.get("error") if head == name else grade.get("lane") == name for grade in grades)

    @pass_times.step("hold")
    def _hold(
        self, request: GradeRequest, lane: str, ref: str, now_ms: int, limit: dict[str, int] | None = None
    ) -> str:
        """Hold a head and its grade ref in its lane's quiet window; a new head of the lane restarts the window, but a
        newer push to dev keeps the start of the window of the push it replaces, so pushes that come in at every pass
        do not hold dev ungraded. The held head arriving again with a grade ref keeps its window and takes that ref,
        while a gate of the held head that names another base, or none, replaces it, unless it is the scheduler's own
        regrade. A request that names a pull request first drops the waiting notice of its head, and a request that
        names none, as a signed notice does, is not held while its pull request waits or its resolved merge grade is live."""
        unhold_notice(self.client, request)
        if covered := self._covered(request, ref):
            return f"left {request.head} to {covered}"
        name = f"{request.repo}|{lane}|{int(request.tier)}"
        held = self.client.hget(WAITING, name)
        waiting = None if held is None else json.loads(held)
        held_base = "" if waiting is None else waiting["request"].get("named_base", "")
        same_base = request.bypass_negative or request.named_base == held_base
        if waiting is not None and waiting["request"]["head"] == request.head and same_base:
            if ref:
                self.client.hset(WAITING, name, json.dumps({**waiting, "ref": ref, **(limit or {})}))
            return f"holding {request.head}"
        dev_push = lane == DEV and request.tier == Priority.PROMOTION
        since = waiting["since"] if waiting is not None and dev_push else now_ms
        waiting = {"request": asdict(request), "lane": lane, "ref": ref, "since": since, **(limit or {})}
        self.client.hset(WAITING, name, json.dumps(waiting))
        return f"received {request.head} on {lane}"

    hold = _hold

    @pass_times.step("covered")
    def _covered(self, request: GradeRequest, ref: str) -> str:
        """Return what already covers a bare-head request so it need not be held: another entry of the `WAITING`
        hash naming a pull request number of the same repository and head, or a live grade of that head already on
        a resolved merge; empty when the request itself cannot yield or neither covers it."""
        if request.pull_number or request.plant or request.bypass_negative or request.tier not in YIELDING_TIERS:
            return ""
        if request.gate or ref.startswith(GRADE_REFS):
            return ""
        for name, raw in self.client.hgetall(WAITING).items():
            if request.head not in raw:
                continue
            waiting = json.loads(raw)["request"]
            if waiting["repo"] == request.repo and waiting["head"] == request.head and waiting.get("pull_number"):
                return f"pull request {waiting['pull_number']} waiting in {name}"
        for state in self._siblings(request):
            if state.graded_commit:
                return f"its live grade {state.run} on the merge"
        return ""

    def _close(self, closed: HeadEvent, lane: str) -> str:
        """End what a closed pull request holds in its lane of the pull request class, told by its base, which
        GitHub sets at a pull request's last head and repeats when it closes: the waiting head of that base and the
        live grades of the lane's head of that base, with the pending jobs of that head unless another live grade of
        any repository grades it, since a job names its head alone. Their open checks end as cancelled. A waiting head or a grade
        pushed to a grade ref stays, so does the same lane of the hotfix class, and so does what carries another
        base, the work of another pull request of the same head branch: while the lane holds live grades of one
        head against two bases, the lane also keeps its waiting head."""
        repo = closed.repo
        name = f"{repo}|{lane}|{int(Priority.PULL_REQUEST)}"
        origins = self._origins()
        run = self._pivot(name, closed, lane, origins)
        if run is None:
            ended = self._unwait(name, closed.base)
        else:
            ended = self._end(name, run, self._bases(run, lane, origins, closed.base), closed.base, origins)
        return f"closed {lane} of {repo}: {', '.join(ended) or 'nothing held'}"

    def _pivot(self, name: str, closed: HeadEvent, lane: str, origins: Mapping[str, Mapping[str, Any]]) -> str | None:
        """Return the live grade a close starts from: the run the lane names while it is live and pushed to no
        grade ref, else the first live pull request grade of the closed head, pushed to no grade ref, that names
        the lane, since the lane may name a grade that finished or was pushed to a grade ref while an older grade
        of that head still runs; none when the lane holds neither."""
        named = self.client.get(f"{LANES}{name}")
        origin = None if named is None else origins.get(named)
        if named is not None and origin is not None and not origin["ref"]:
            return named
        head = {"repo": closed.repo, "head": closed.head}
        grades = ((run, self.grade(run)) for run in sorted(origins) if stale_heads.twin(head, origins[run]))
        return next((run for run, grade in grades if grade is not None and grade.lane == lane), None)

    def _bases(self, run: str, lane: str, origins: Mapping[str, Mapping[str, Any]], lost: str) -> dict[str, str]:
        """Return the base of a lane's run and of every other live pull request grade of its head that names the
        lane, by run; the lane's run counts as of the given base when its grade document is gone."""
        same = [name for name in sorted(origins) if name == run or stale_heads.twin(origins[run], origins[name])]
        grades = {name: self.grade(name) for name in same}
        return {
            name: lost if grade is None else grade.base
            for name, grade in grades.items()
            if name == run or (grade is not None and grade.lane == lane)
        }

    def _end(
        self, name: str, run: str, bases: Mapping[str, str], base: str, origins: Mapping[str, Mapping[str, Any]]
    ) -> list[str]:
        """End, of the live grades a lane holds of its head, those of the closed pull request's base, and the
        waiting head of that base unless the lane holds grades of two bases. A grade of another base that stays
        keeps the lane; when none stays, the pending jobs of the head go unless another live grade grades it."""
        gone, stay = stale_heads.closing(bases, base)
        ended = [] if len(set(bases.values())) > 1 else self._unwait(name, base)
        if not gone:
            return ended
        head = origins[run]["head"]
        kept = {origin["head"] for live, origin in origins.items() if live not in gone}
        dropped = [] if head in kept else self._drop_pending(head, self.queue.drop)
        refused: list[str] = []
        for each in gone:
            refused += retired_checks.cancel(self, each, "its pull request closed", gone)
            self._forget(each)
        if not stay:
            return [*ended, f"retired {', '.join(gone)}, dropped {len(dropped)} pending units", *refused]
        if self.client.get(f"{LANES}{name}") in gone:
            self.client.set(f"{LANES}{name}", stay[0])
        return [f"retired {', '.join(gone)}, {stay[0]} still grades {head}", *refused]

    def _unwait(self, name: str, base: str) -> list[str]:
        """Drop a lane's waiting head when it carries the given base and was pushed to no grade ref, and name what
        was dropped."""
        held = self.client.hget(WAITING, name)
        waiting = None if held is None else json.loads(held)
        if waiting is None or waiting.get("ref") or waiting["request"]["base"] != base:
            return []
        self.client.hdel(WAITING, name)
        return [f"dropped the waiting head {waiting['request']['head']}"]

    def _hold_unmerged(
        self, name: str, held: dict[str, Any], now_ms: int, unmerged: int, head: str, error: Exception
    ) -> str:
        """Hold a head whose merge resolution failed again, restarting its waiting window under `UNMERGED_TRIES`; at
        it, give up on asking for a merge without restarting the window, so the next pass starts the head bare at
        once with no further call of the merges port."""
        tries = unmerged + 1
        if tries < UNMERGED_TRIES:
            self.client.hset(WAITING, name, json.dumps({**held, "since": now_ms, "unmerged": tries}))
            return f"holding {head}: {error}"
        self.client.hset(WAITING, name, json.dumps({**held, "unmerged": tries}))
        return f"the lab gives up on a merge of {head}: {error}"

    @pass_times.step("ahead")
    def _ahead(self, windowed: Iterable[GradeRequest]) -> None:
        """Ask ahead for the test merge of each head still in its quiet window, through the port that reads
        nothing: only a head that names a pull request and is no plant, the heads `_merge_resolution` resolves a
        merge for. The refs that carry each of them are listed ahead too, beside the pass."""
        for request in windowed:
            self.reach.ask(request.repo, request.head, self.ports.expander.carried)
            if request.pull_number and not request.plant:
                self.ports.ahead(request.repo, request.pull_number, request.head)

    @pass_times.step("waiting")
    def _waiting(
        self, now_ms: int
    ) -> tuple[list[GradeRequest], list[tuple[str, str, dict[str, Any], GradeRequest]], list[GradeRequest]]:
        """Return the waiting heads no pause and no rate limit holds by urgency and age: quiet requests, due entries and
        all requests for manifest read-ahead. Hotfix heads and gate heads with a resolved base have no quiet window. A
        push to dev is only in the third list while the lab grades an earlier one, whose pending mutation units, and all
        pending units once it is old, `merged_retirement.overtake` ends."""
        pauses = control.paused(self.client)
        windowed: list[GradeRequest] = []
        ahead: list[GradeRequest] = []
        due: list[tuple[str, str, dict[str, Any], GradeRequest]] = []
        for name, raw in sorted(self.client.hgetall(WAITING).items(), key=_urgency):
            held = json.loads(raw)
            request = _request(held["request"])
            lane, tier = held["lane"], request.tier
            waits = lane == DEV and tier == Priority.PROMOTION and self._grades_another(request, lane)
            if control.holds(pauses, CLASSES[tier], request.head, lane) or now_ms < held.get("limited_ms", 0):
                continue
            ready_gate = request.gate and bool(request.base)
            quiet = 0 if ready_gate or request.tier == Priority.HOTFIX else self.settings.quiet_ms
            if waits or now_ms - held["since"] < quiet:
                ahead.append(request)
                if not waits:
                    windowed.append(request)
            else:
                due.append((name, raw, held, request))
        return windowed, due, ahead

    def _grades_another(self, request: GradeRequest, lane: str) -> bool:
        """Whether the grade a request's lane names is live and grades another head."""
        origin = self._origins().get(self.client.get(f"{LANES}{request.repo}|{lane}|{int(request.tier)}"))
        return origin is not None and origin["head"] != request.head

    @pass_times.step("release")
    @ref_listing.shared()
    def _release(self, now_ms: int) -> list[str]:
        """Look at up to `LOOKED_AT_PER_PASS` held heads whose quiet window ended, except one a pause of its class
        holds: the most urgent class first and the longest waiting first within a class. A head still quiet or paused
        takes no place among those looked at, and the rest wait for a later pass, so every pass reaches admission.
        `_waiting` names those heads and the heads still quiet whose class is not paused, and the pass asks ahead
        for the test merge of each of the latter before it looks at any head, however few it then looks at, so the
        read at the end of its window finds the answer waiting.
        A head whose manifest fetch still runs off the pass keeps its place and its window for the next pass; one
        whose fetch GitHub never answered or answered with a server error waits out the window again, its count of
        such fetches in a row kept in its waiting entry, until the `UNANSWERED_FETCHES`th one; one GitHub refused for a
        rate limit waits until that is over, uncounted. A pull request or hotfix head whose merge resolution still runs
        off the pass is held as a running fetch is; one GitHub answered with no merge yet, or never answered or
        answered with a server error, waits out the window again, its count of such tries kept in its waiting entry; at
        the `UNMERGED_TRIES`th the lab gives up on a merge of the head and keeps its window unrestarted, so the next
        pass starts it bare with the fallback at once, with no further call of the merges port.
        Neither takes one of the `STARTS_PER_PASS` places, only one of the `LOOKED_AT_PER_PASS` looked at, so the
        pass moves on to the next waiting head instead of stalling on it. A head keeps its waiting entry while it is
        checked and expanded, with the count of starts begun and not finished in it, so a pass stopped inside a
        start finds the head again; a head that already counts `CUT_SHORT_STARTS` such starts is refused instead of
        started. Starting a head, retiring it, refusing it or dropping it after its last expansion failure each take
        one of those `STARTS_PER_PASS` places, since each is the pass's last word on that head. After any of them the
        memory the pass freed is given back to the system."""
        actions: list[str] = []
        started = looked_at = 0
        windowed, due, ahead = self._waiting(now_ms)
        self._ahead(windowed)
        for name, raw, held, request in due:
            looked_at += 1
            ref = held.get("ref", "")
            starts = held.get("starts", 0)
            unmerged = held.get("unmerged", 0)
            if starts >= CUT_SHORT_STARTS:
                started += 1
                self.client.hdel(WAITING, name)
                cut = f"{starts} starts of {request.head} in a row were begun and not finished"
                actions.extend(self._refuse(request, held["lane"], ref, unexpanded.CutShort(cut), now_ms))
            else:
                self.client.hset(WAITING, name, json.dumps({**held, "starts": starts + 1}))
                began = time.monotonic()
                try:
                    actions.append(self._start(request, held["lane"], ref, now_ms, name, unmerged))
                    started += 1
                except (FetchPending, merges.MergePending, verdict_bus.VerdictsUnreachable) as error:
                    self.client.hset(WAITING, name, mutation_build.kept(error, held, raw))
                    looked_at -= mutation_build.placeless(error)
                    actions.append(f"holding {request.head}: {error}{mutation_build.spent(error, began)}")
                    if isinstance(error, verdict_bus.VerdictsUnreachable):
                        break
                except HOLD_ERRORS as error:
                    limit = limit_of(error, now_ms)
                    fetches = held.get("unanswered", 0) + (0 if limit else 1)
                    if fetches < UNANSWERED_FETCHES:
                        self.client.hset(
                            WAITING, name, json.dumps({**held, "since": now_ms, "unanswered": fetches, **limit})
                        )
                        actions.append(f"holding {request.head}: {error}{limit_end(limit)}")
                    else:
                        started += 1
                        self.client.hdel(WAITING, name)
                        actions.extend(self._refuse(request, held["lane"], ref, unanswered(fetches, error), now_ms))
                except (Unmerged, merges.MergeRefused) as error:
                    actions.append(self._hold_unmerged(name, held, now_ms, unmerged, request.head, error))
                except (
                    subprocess.CalledProcessError,
                    ValueError,
                    KeyError,
                    SyntaxError,
                    yaml.YAMLError,
                    jsonschema.ValidationError,
                ) as error:
                    started += 1
                    self.client.hdel(WAITING, name)
                    actions.extend(self._refuse(request, held["lane"], ref, error, now_ms))
                except Exception as error:
                    let_go(self.client, name, error)
                    raise
            if started == STARTS_PER_PASS or looked_at == LOOKED_AT_PER_PASS:
                break
        self.lists_ahead(ahead)
        _give_back(started)
        return actions

    def _refuse(self, request: GradeRequest, lane: str, ref: str, error: Exception, now_ms: int) -> list[str]:
        """Name the failed expansion of a head and post its completed required check run with conclusion failure, so the
        head shows a lab status; a head pushed to a grade ref, which GitHub does not hold, keeps a failed grade."""
        reason = git_auth.failure(error)
        refused = f"cannot expand {request.head}: {reason}"
        if ref.startswith(GRADE_REFS):
            unexpanded.keep(self, request, lane, ref, f"{type(error).__name__}: {reason}")
            return [refused]
        title = f"{CLASSES[request.tier]} grade cannot expand"
        against = f"cannot expand {request.head} against {request.base or 'no base'}: {reason}"
        return [refused, *self._fail(request, title, against, f"unexpanded-{now_ms}")]

    def _fail(self, request: GradeRequest, title: str, reason: str, external: str) -> list[str]:
        """Post a completed required check run with conclusion failure and the reason as its summary on a head with no
        plan; such a head has no authoritative gates, so the check posts as lab-shadow/required. The post is tried
        once, outside the post holds, and a post the App token, GitHub or the network refuses is recorded and not
        retried, since the head keeps no grade. A head already refused or retired once in this pass finds its
        required check already completed and that is recorded instead of posted again."""
        output = Output(title, reason, (), external, "unknown", f"{request.repo}/commit/{request.head}")
        try:
            self.ports.checks(_slug(request.repo)).post(request.head, REQUIRED, "completed", "failure", output, True)
        except (GitAuthRefused, PostRefused, OSError) as refusal:
            return [f"cannot post the failed {REQUIRED} check on {request.head}: {refusal}"]
        except MoveRefused:
            return [f"the failed {REQUIRED} check of {request.head} was already posted in this pass"]
        return []

    def _retire(self, request: GradeRequest, now_ms: int) -> str:
        """Retire a head no ref every node mirror fetches reaches, placing none of its units since no worker could
        fetch it; a pull request head also gets the failed required check run naming that reason, and a refused post
        of it is recorded in the same action."""
        reason = f"no branch or pull request head ref of {request.repo} carries {request.head}"
        refusals: list[str] = []
        if request.tier == Priority.PULL_REQUEST:
            refusals = self._fail(request, f"{CLASSES[request.tier]} grade retired", reason, f"uncarried-{now_ms}")
        return "; ".join([f"retiring {request.head}: {reason}", *refusals])

    @pass_times.step("origins")
    def _origins(self) -> dict[str, dict[str, Any]]:
        """Return the origin of every live grade by run: its class, repository, head and grade ref. A live grade with
        no origin recorded gets one from its grade document, and the origin of a run that is no longer live is
        removed, so a pass reads a grade document here once in the life of a grade at most."""
        live = self.client.smembers(LIVE)
        recorded = {run: json.loads(raw) for run, raw in self.client.hgetall(ORIGINS).items()}
        for run in sorted(recorded.keys() - live):
            self.client.hdel(ORIGINS, run)
        origins = {run: origin for run, origin in recorded.items() if run in live}
        for run in sorted(live - recorded.keys()):
            raw = stored_grade(self.client, GRADES + run)
            if raw is None:
                continue
            grade = grade_document(raw)
            origin = _origin(grade["tier"], grade["repo"], grade["head"], grade.get("ref", ""))
            self.client.hset(ORIGINS, run, origin)
            origins[run] = json.loads(origin)
        return origins

    def _forget(self, run: str) -> None:
        """Delete a run's grade document, take it out of the live set and its head's, then delete the origin that names
        its head; a pass that ends before the exit leaves a live run with no document, which a later pass retires
        again or forgets, and one that ends after it leaves an origin that `_origins` removes."""
        self.client.delete(GRADES + run)
        self._drop(run)
        self.client.hdel(ORIGINS, run)

    @pass_times.step("retire_groups")
    def _retire_groups(self) -> list[str]:
        """Close every live merge group grade whose head no merge group ref of its repository carries and the dev
        branch of that repository does not reach, an ejected group, listing the refs of each such repository once: the
        run is forgotten and the pending jobs of its head are dropped unless another live grade of any repository
        grades that head, since a job names its head alone. Its open checks end as cancelled, and nothing is recorded as
        evidence or counted as graded. A head dev reaches merged with its group and keeps grading to its verdict. A grade pushed to a grade ref is
        never retired, and a listing or dev reach check
        git cannot produce retires nothing of that repository and is named in the actions."""
        origins = self._origins()
        groups = {
            run: origin for run, origin in origins.items() if origin["tier"] == Priority.QUEUE and not origin["ref"]
        }
        actions: list[str] = []
        gone: dict[str, tuple[str, str]] = {}
        for repo in sorted({origin["repo"] for origin in groups.values()}):
            try:
                carried = self.ports.expander.groups(repo)
                ejected = {
                    run: (repo, origin["head"])
                    for run, origin in groups.items()
                    if origin["repo"] == repo
                    and origin["head"] not in carried
                    and not self._dev_reaches(repo, origin["head"])
                }
            except (subprocess.SubprocessError, GitAuthRefused) as error:
                actions.append(f"cannot list the merge groups of {repo}: {error}")
                continue
            gone.update(ejected)
        kept = {origin["head"] for run, origin in origins.items() if run not in gone}
        for run, (repo, head) in sorted(gone.items()):
            dropped = [] if head in kept else self._drop_pending(head, self.queue.drop)
            reason = f"no merge group ref of {repo} carries {head}"
            refused = retired_checks.cancel(self, run, reason, gone)
            self._forget(run)
            actions += [f"retired {run}: {reason}, dropped {len(dropped)} pending units", *refused]
        return actions

    def _dev_reaches(self, repo: str, head: str) -> bool:
        """Return whether the dev branch of the repository reaches a merge group head, asking the expander only until
        it answers yes, since dev never rewinds. The first yes demotes the head's queue class jobs, so every live merge
        group's units lease before them, and is remembered only once the demote returns, so a failed one runs again on
        the next pass."""
        if (repo, head) not in self._reached:
            if not self.ports.expander.dev_reaches(repo, head):
                return False
            self.queue.demote(head)
            self._reached.add((repo, head))
        return True

    @pass_times.step("merge_resolution")
    def _merge_resolution(self, request: GradeRequest, tries: int) -> tuple[GradeRequest, bool]:
        """Resolve the test merge GitHub built for a pull request or hotfix request that is not a plant: with the
        merge, the request graded on it and no fallback; with none yet and `tries` under `UNMERGED_TRIES`, raise
        Unmerged, or let a refused, unanswered or still pending resolution raise its own `merges.MergeRefused`
        family, for the caller to hold and spend one more try on; at the bound, the request bare with its
        fallback remembered. A request naming no pull request, or a plant, resolves nothing and starts bare
        with no fallback."""
        if not (request.pull_number and not request.plant):
            return request, False
        if tries >= UNMERGED_TRIES:
            return request, True
        resolved = self.ports.merges(request.repo, request.pull_number, request.head)
        if resolved is None:
            raise Unmerged(
                f"GitHub has resolved no merge of {request.repo}#{request.pull_number} for "
                f"{request.head} with that head as its second parent, yet"
            )
        return replace(request, graded_commit=resolved[0]), False

    def _regrade(self, state: State, request: GradeRequest, now_ms: int) -> list[str]:
        """Start a required-frame regrade of state's head, holding it on an unanswered fetch or a pending merge; any
        other failed merge resolution also counts as one of its tries, kept on the grade document across restarts."""
        try:
            return [self._start(request, state.lane, state.ref, now_ms, name="", tries=state.unmerged)]
        except (*HOLD_ERRORS, merges.MergePending, verdict_bus.VerdictsUnreachable) as error:
            return [f"holding the required-frame regrade of {state.head}: {error}"]
        except (Unmerged, merges.MergeRefused) as error:
            state.unmerged += 1
            self._keep(state)
            return [f"holding the required-frame regrade of {state.head}: {error}"]

    @pass_times.step("start")
    def _start(self, request: GradeRequest, lane: str, ref: str, now_ms: int, name: str, tries: int) -> str:
        """Open a grade of a head and the grade ref it was pushed to: supersede the lane's older head, place every unit
        and hold the store's misses for the budget; a request that bypasses negative verdicts grades again under a run
        of its own. A head no ref every node mirror fetches reaches is retired before expansion, unless it was pushed
        to a grade ref, which the lab remote serves. A pull request or hotfix request that is not a plant resolves
        the test merge GitHub built for its pull request first, through `_merge_resolution`, raising Unmerged while
        GitHub has none yet and `tries` is under `UNMERGED_TRIES`; at the bound it grades the bare head and the
        state remembers the fallback. A request that resolved a merge also replaces, through `_replace_others`,
        every other live pull request or hotfix grade of its head on a different commit, in any lane, carrying
        their unfinished jobs into this one. Of all jobs carried only those the queue still holds are taken over; any
        other unit gets a new job. A gate head held with no base gets it first. The waiting field of `name`
        comes out of the hash before a retirement, once the lane names a grade that already exists, or in the
        transaction that stores the new grade and makes it live, so a start that stops earlier is repeated."""
        request = head_bases.read_again(request, self.ports.expander)
        built = self.builds.wait(request)
        listed = self.ports.expander.reachable
        if not ref.startswith(GRADE_REFS) and not self.reach(request.repo, request.head, listed):
            self.client.hdel(WAITING, name)
            return self._retire(request, now_ms)
        request, fallback = built or self._merge_resolution(request, tries)
        plan = self.ports.expander.expand(request)
        placed = [unit for units in plan.gates.values() for unit in units]
        verdicts = self.store.reader(placed, bypass_negative=request.bypass_negative)
        unexpanded.clear(self, request)
        inputs = GradeInputs(
            request.repo, request.head, request.base, CLASSES[request.tier], plan.grader, request.graded_commit
        )
        run = grade_key(inputs)
        carried: dict[str, str] = {}
        if existing := self.grade(run):
            if not request.bypass_negative:
                matching = self._matching(request, lane, run, plan.required)
                if matching is not None:
                    self._take_lane(request, lane, matching)
                    self.client.hdel(WAITING, name)
                    self.builds.drop(request)
                    return f"already graded {matching}"
            if existing.required != list(plan.required):
                carried = self._replace_frame(existing)
            run = f"{run}-{now_ms}"
        carried.update(self._supersede(request, lane))
        carried.update(self._replace_others(request))
        carried = self.queue.held(carried)
        state = State(
            run=run,
            repo=request.repo,
            head=request.head,
            base=request.base,
            tier=int(request.tier),
            lane=lane,
            tree=plan.tree,
            grader=plan.grader,
            flags=plan.flags,
            outputs={
                job: dict(values)
                for job, values in plan.outputs.items()
                if job != github_gate.OUTPUT or self.ports.gate_results is not None
            },
            skipped=sorted(plan.skipped),
            ref=ref,
            manifest=plan.manifest,
            idle=sorted(plan.idle),
            authoritative=sorted(plan.authoritative),
            merge_base=plan.merge_base,
            graded_commit=plan.graded_commit,
            merge_fallback=fallback,
            required=list(plan.required),
            pull_number=request.pull_number,
            promotion=request.promotion,
            posts_gate=plan.posts_gate,
            left_out=list(plan.left_out),
            elsewhere=list(plan.elsewhere),
            ungraded=dict(plan.ungraded),
            unlisted=plan.unlisted,
            times=plan.times,
            asked_ms=request.asked_ms,
            started_ms=now_ms,
        )
        source = self._merge_group(request, plan.tree)
        misses: list[Unit] = []
        for gate, units in plan.gates.items():
            if source is not None and gate in source.gates:
                state.times = source.times
                state.gates[gate] = list(source.gates[gate])
                state.units.update({ref: replace(source.units[ref]) for ref in source.gates[gate]})
                continue
            state.gates[gate] = [self._place(state, unit, verdicts, carried, misses) for unit in units]
        keep_manifests(self.objects, misses)
        origin = _origin(state.tier, state.repo, state.head, state.ref)

        def stored(pipe: Any) -> None:
            stage_grade(pipe, asdict(state))
            self._heads.join(pipe, run, state.head, origin, f"{LANES}{request.repo}|{lane}|{int(request.tier)}")
            pipe.hdel(WAITING, name)

        self.client.transaction(stored, GRADES + run)
        self.builds.drop(request)
        merged_retirement.register(self, run, lane)
        return f"grading {run} with {len(misses)} of {len(state.units)} units held"

    def _matching(self, request: GradeRequest, lane: str, run: str, required: tuple[str, ...]) -> str | None:
        latest = self.client.get(f"{LANES}{request.repo}|{lane}|{int(request.tier)}")
        for candidate in dict.fromkeys((run, latest)):
            if candidate is None or not (candidate == run or candidate.startswith(f"{run}-")):
                continue
            state = self.grade(candidate)
            if state is not None and not state.superseded and state.required == list(required):
                if self.ports.gate_results is not None and (request.gate or request.promotion):
                    if github_gate.OUTPUT not in state.outputs or request.asked_ms > state.asked_ms:
                        continue
                return candidate
        return None

    def _replace_frame(self, state: State) -> dict[str, str]:
        state.superseded = True
        self.save(state)
        self._drop(state.run)
        return {ref: slot.job for ref, slot in state.units.items() if slot.job and not (slot.outcome or slot.held)}

    def _merge_group(self, request: GradeRequest, tree: str) -> State | None:
        """Return the passing merge group grade of the tree a push grade grades, if one exists."""
        if request.tier != Priority.PROMOTION:
            return None
        run = self.client.get(f"{TREES}{request.repo}|{tree}")
        return None if run is None else self.grade(run)

    def _siblings(self, request: GradeRequest) -> Iterator[State]:
        """Yield the live, not superseded pull request or hotfix grades of a request's head that carry no grade
        ref, whatever their lane: filtered from `_origins` alone, reading a grade document only for a match."""
        for run, origin in self._origins().items():
            if origin["repo"] != request.repo or origin["head"] != request.head:
                continue
            if origin["tier"] not in YIELDING_TIERS or origin["ref"]:
                continue
            state = self.grade(run)
            if state is not None and not state.superseded:
                yield state

    def _replace_others(self, request: GradeRequest) -> dict[str, str]:
        """Replace, through `_replace_frame`, every sibling grade of a resolved request's head on a different
        commit, the bare head a notice asked for or an older merge, whatever its lane, and return their carried
        unfinished jobs by unit. A request that resolved no merge, or a sibling on the same commit, is untouched."""
        if not request.graded_commit:
            return {}
        carried: dict[str, str] = {}
        for state in self._siblings(request):
            if state.graded_commit != request.graded_commit:
                carried.update(self._replace_frame(state))
        return carried

    def _supersede(self, request: GradeRequest, lane: str) -> dict[str, str]:
        """Drop the pending and held units of the lane's older head and return its unfinished jobs by unit."""
        previous = self.client.get(f"{LANES}{request.repo}|{lane}|{int(request.tier)}")
        old = None if previous is None else self.grade(previous)
        if old is None:
            return {}
        if old.head == request.head:
            if old.required != list(_frame_required(old.tier, _scope(old))):
                return self._replace_frame(old)
            return {}
        dropped = set(self._drop_pending(old.head, self.queue.supersede))
        old.superseded = True
        for slot in old.units.values():
            if slot.held:
                slot.held, slot.outcome = False, DROPPED
        self.save(old)
        return {
            ref: slot.job
            for ref, slot in old.units.items()
            if slot.job and not slot.outcome and slot.job not in dropped
        }

    def _take_lane(self, request: GradeRequest, lane: str, run: str) -> None:
        """Give a head whose grade already exists its lane: the lane's older head is superseded and the lane names
        the head's run, so a head first graded outside its pull request lane still holds that lane."""
        self._supersede(request, lane)
        self.client.set(f"{LANES}{request.repo}|{lane}|{int(request.tier)}", run)
        merged_retirement.register(self, run, lane)

    def _place(self, state: State, unit: Unit, read: Verdicts, carried: Mapping[str, str], misses: list[Unit]) -> str:
        """Answer a unit from the store, a carried job or a new job held for the budget, counting the store lookup, and
        return its ref."""
        ref = f"{unit.kind}:{unit.key}"
        if ref in state.units:
            return ref
        slot = Slot(unit.kind, unit.key, list(unit.members), manifest_digest=unit.manifest_digest)
        verdict = read(unit.kind, unit.key)
        lookup = contract.CACHE_MISSES_TOTAL if verdict is None else contract.CACHE_HITS_TOTAL
        self.registry.inc(lookup, 1.0, {"cache": caches.VERDICT})
        if verdict is not None:
            slot.outcome, slot.flaky = PASSED if verdict.passed else FAILED, verdict.flaky
        elif ref in carried:
            slot.job = carried[ref]
        else:
            slot.job, slot.held = job_id(state.head, unit), True
            misses.append(unit)
        state.units[ref] = slot
        return ref

    @pass_times.step("reap")
    def _reap(self, now_ms: int) -> list[str]:
        """Once the hold is over, requeue each expired lease while the lost retries allow, in the class _soonest names, else mark its unit lost, counting
        either, name the crash reason its worker recorded, and clear the deletion cost of a worker pod whose last lease
        it reaped."""
        actions: list[str] = []
        if not self.reap_hold.over(now_ms) or not (ended := self.queue.expired(now_ms)):
            return actions
        ranks, lost, retention_ms = self._ranks(), self.settings.retries.lost, self.settings.retention_ms
        for expired in ended:
            job = self.queue.job(expired)
            if job is not None and (
                state := self.queue.reap(job, now_ms, lost, retention_ms, rank=_soonest(job, ranks))
            ):
                self.registry.inc(REAPED[state])
                actions += job.reaped(state)
                release(self.queue, self.ports.pods, job.worker)
        return actions

    @pass_times.step("admit")
    def _admit(self, now_ms: int) -> list[str]:
        actions: list[str] = []
        held = sorted((quiet.tier, run) for run, quiet in self._quiets.items() if quiet.held)
        if not held:
            return actions
        with pass_times.part("offers"):
            self.queue.prune(now_ms - READY_MS)
        room = admission.Slots(self, now_ms)
        admissible = (run for tier, run in held if room.allows(tier))
        for state in filter(None, map(pass_times.step("held grades")(self.grade), admissible)):
            admitted: list[Unit] = []
            for slot in _solo_first(state.units.values()):
                if slot.held and room.allows(state.tier):
                    slot.held = False
                    admitted.append(
                        Unit(slot.kind, slot.key, tuple(slot.members), manifest_digest=slot.manifest_digest)
                    )
                    room.take()
            if admitted:
                base = state.merge_base or state.base
                spare = [unit for unit in admitted if _spare(state.tier, unit.kind)]
                prompt = [unit for unit in admitted if not _spare(state.tier, unit.kind)]
                enqueue = pass_times.step("enqueue")(self.queue.enqueue)
                if prompt:
                    needs = charged(prompt, gate=state.ref == DEV_REF or bool(state.promotion))
                    enqueue(prompt, state.head, needs, base, state.grader, state.tier, state.graded_commit)
                if spare:
                    priority = int(Priority.BACKFILL)
                    enqueue(spare, state.head, charged(spare), base, state.grader, priority, state.graded_commit)
                if (state.repo, state.head) in self._reached:
                    with pass_times.part("demote"):
                        self.queue.demote(state.head)
                self._keep(state)
                actions.append(f"enqueued {len(admitted)} units of {state.run}")
        return actions

    @pass_times.step("advance")
    def _advance(self, run: str, tiers: Mapping[str, int], places: Places, now_ms: int) -> list[str]:
        """Collect a grade's finished jobs, each counted in its tier, post its check runs and close it once every unit
        is final and every check run is posted or refused for good, counting the closed grade. A grade whose summary
        leaves nothing to advance is neither read nor written, and a grade the pass left unchanged is written only to
        give it its first revision."""
        quiet = self._quiets.get(run)
        if quiet is not None and quiet.revision and self._settled(quiet, places, now_ms):
            return []
        raw = stored_grade(self.client, GRADES + run)
        if raw is None:
            self._drop(run)
            return [f"forgot {run}"]
        state = _parse(raw)
        queued = [slot for slot in state.units.values() if not (slot.outcome or slot.held) and slot.job]
        for slot, job in zip(queued, self.queue.jobs([slot.job for slot in queued])):
            self._collect(slot, job, tiers, state)
        scope = _scope(state)
        if not state.superseded and state.required != list(_frame_required(state.tier, scope)):
            self._keep(state)
            return self._regrade(state, loads.request(state, again=False), now_ms)
        actions = [*unbuilt.end(self, state), *self._post(state, now_ms)]
        if (
            all(slot.outcome for slot in state.units.values())
            and not _moved(state)
            and _checks(state)[REQUIRED][0] == "completed"
        ):
            told = gate_times.told(self.queue, self.store, state, now_ms)
            self._drop(run)
            state.conclusion = refused_posts.conclusion(state, REQUIRED)
            if state.tier == Priority.QUEUE and state.conclusion == "success":
                self.client.set(f"{TREES}{state.repo}|{state.tree}", run)
            evidence.record(self.objects, _evidence(state))
            self.times.save(_slug(state.repo))
            graded = {"class": CLASSES[state.tier], "conclusion": state.conclusion}
            self.registry.inc(contract.HEADS_GRADED_TOTAL, 1.0, graded)
            actions += [f"completed {run} {state.conclusion}", *told]
        if quiet is None or not quiet.revision or grade_fields(asdict(state)) != raw:
            self._keep(state)
        return actions

    @pass_times.step("collect")
    def _collect(self, slot: Slot, job: Job | None, tiers: Mapping[str, int], state: State) -> None:
        """Take a finished job read for an open slot into it in the class of its tier; a vanished job was dropped."""
        if job is None:
            slot.outcome = DROPPED
            unit_reports.keep(self.objects, state, slot, None, None)
        elif job.state in FINISHED:
            self._finished(slot, job, tiers[job.id], state)
        else:
            slot.started = slot.started or job.state == "leased"

    @pass_times.step("finished")
    def _finished(self, slot: Slot, job: Job, tier: int, state: State) -> None:
        """Count the finished attempt once and retain its outcome unless the retry policy runs it again; a job that ran
        again drops its kept flake rows once it ends. With `counting`, a passed job is counted beside the pass, maybe
        after its outcome is stored, since one count takes 0.4 to 0.7 seconds of a slow store and nothing runs or
        replaces that job again. Any other job is counted before its outcome is retained."""
        uploaded = self._uploaded(job)
        if uploaded is not None:
            count = partial(self._count, job, tier, uploaded[0])
            if self.counting is not None and job.outcome == PASSED and self.counting.room():
                self.counting.run(count, f"lab unit {job.id} is not counted")
            else:
                count()
        stale_heads.retire_unserved(self.queue, self.ports.expander.reachable, job, state.repo, state.head)
        if not self._rerun(job):
            slot.outcome = job.outcome
            slot.flaky = self._remember(job, uploaded, state)
            unit_reports.keep(self.objects, state, slot, job, uploaded)
            rerun_rows.ended(self.objects, job)

    def _count(self, job: Job, tier: int, report: Mapping[str, Any]) -> None:
        """Observe the report of a finished attempt in the class of its tier, only for the first count of it."""
        if self.queue.tally(job):
            named = job_of(job.unit.members) if job.unit.kind == "static" else ""
            metrics.observe_unit(self.registry, CLASSES[tier], job.unit.kind, job.requirement.slots, report, named)

    @pass_times.step("rerun")
    def _rerun(self, job: Job) -> bool:
        """Move a finished job back to pending when the retry policy allows its outcome a rerun, a failed test job
        first storing this run's flake rows in place of any an earlier run kept, so it is runnable again only once they
        are stored; return whether it moved, a refused move keeping no rows. It runs again in the class
        _soonest names."""
        if decide(UnitResult(job.outcome, job.attempts), self.settings.retries) != "retry":
            return False
        rank = _soonest(job, self._ranks())
        return rerun_rows.rerun(self.objects, job, partial(self.queue.retry, rank=rank))

    @pass_times.step("remember")
    def _remember(self, job: Job, uploaded: tuple[dict[str, Any], bytes] | None, state: State) -> bool:
        """Store the verdict of a graded job from the report and log its worker uploaded, write a flaky verdict's flake
        rows once as JSON lines in its flakes object, keep the times a passed test unit measured, and note the files
        its batch opened outside the repository's manifest under the manifest commit the grade keyed on; a lost or
        unrun job is no verdict. A job that passes on a rerun after a failed run kept flake rows is flaky, and its
        report's own flake rows win over the kept ones. Return whether the verdict is flaky."""
        if job.outcome in UNSTORED or uploaded is None:
            return False
        report, log = uploaded
        passed = job.outcome == PASSED
        kept = rerun_rows.kept(self.objects, job) if passed and job.attempts else []
        flaky = passed and (bool(report.get("flaky")) or bool(kept))
        verdict = Verdict(job.unit.kind, job.unit.key, passed, flaky, float(report.get("seconds", 0.0)))
        self.store.put(verdict, report, log)
        if passed and job.unit.kind == expand_tests.KIND:
            self.times.note(_slug(state.repo), report.get("durations", {}))
        flakes = report.get("flakes") or kept
        if verdict.flaky and flakes:
            rows = "".join(json.dumps(row) + "\n" for row in flakes)
            self.objects.write_once(flakes_path(verdict.kind, verdict.key), rows.encode())
        if report.get("outside") and state.manifest:
            note_outside(self.objects, state.repo, state.manifest, job.unit.members, report["outside"])
        return flaky

    def _drop_pending(self, head: str, drop: Callable[[str], list[str]]) -> list[str]:
        """Drop the head's pending jobs through drop, a queue drop or supersede, removing the kept flake rows of each
        dropped test job that ran again; return the dropped jobs."""
        return rerun_rows.dropped(self.queue, self.objects, head, drop)

    @pass_times.step("uploaded")
    def _uploaded(self, job: Job) -> tuple[dict[str, Any], bytes] | None:
        """Return the report and log a finished job's worker uploaded, the log empty when it uploaded none; None
        without a report."""
        report_path, log_path = upload_path(job.id, "report"), upload_path(job.id, "log")
        present = set(self.objects.keys(str(PurePosixPath(report_path).parent) + "/"))
        if report_path not in present:
            return None
        log = self.objects.read(log_path) if log_path in present else b""
        return json.loads(self.objects.read(report_path)), log

    @pass_times.step("post")
    def _post(self, state: State, now_ms: int) -> list[str]:
        external = state.outputs.get(github_gate.OUTPUT)
        if external and github_gate.conclusion(external) is None and self.ports.gate_results is not None:
            names = tuple(name for name in external if not name.startswith("_"))
            results = self.ports.gate_results(_slug(state.repo), state.promotion or state.head, names)
            if results is not None:
                state.outputs[github_gate.OUTPUT] = results
        moved = _moved(state)
        if not moved:
            return []
        if state.ref.startswith(GRADE_REFS):
            for check, status, conclusion in moved:
                state.posted[check] = [status, conclusion]
            return [f"left {check} {status} on {state.head} to the relay" for check, status, _ in moved]
        if now_ms < max(state.hold, self.held[state.repo]):
            return []
        if state.superseded:
            return self._post_old(state, now_ms, moved)
        poster = self.ports.checks(_slug(state.repo))
        actions: list[str] = []
        for check, status, conclusion in moved:
            shadow = check not in state.authoritative
            gate = GATE_REQUIRED if check == REQUIRED and state.posts_gate else check
            if check in state.runs:
                poster.seed(state.head, gate, state.run, state.runs[check], str(state.posted[check][0]), shadow)
            else:
                poster.forget(state.head, gate, state.run, shadow)
            output = self._output(state, check, status)
            try:
                state.runs[check] = poster.post(state.head, gate, status, conclusion, output, shadow)
            except (GitAuthRefused, PostRefused, OSError) as error:
                move, until = (check, status, conclusion), now_ms + POST_HOLD_MS
                actions += refused_posts.take(state, move, error, self.held, until)
                if isinstance(error, PostInvalid):
                    continue
                break
            state.posted[check] = [status, conclusion]
            actions.append(f"posted {check} {status} on {state.head}")
        return actions

    def _post_old(self, state: State, now_ms: int, moved: list[tuple[str, str, str | None]]) -> list[str]:
        started = time.monotonic()
        poster = self.ports.checks(_slug(state.repo))
        actions: list[str] = []
        with ThreadPoolExecutor(max_workers=OLD_GRADE_CLOSES) as pool:
            posts: list[Future[int]] = []
            for check, status, conclusion in moved:
                shadow = check not in state.authoritative
                gate = GATE_REQUIRED if check == REQUIRED and state.posts_gate else check
                if check in state.runs:
                    poster.seed(state.head, gate, state.run, state.runs[check], str(state.posted[check][0]), shadow)
                else:
                    poster.forget(state.head, gate, state.run, shadow)
                output = self._output(state, check, status)
                posts.append(pool.submit(poster.post, state.head, gate, status, conclusion, output, shadow))
            for (check, status, conclusion), posted in zip(moved, posts, strict=True):
                try:
                    state.runs[check] = posted.result()
                except (GitAuthRefused, PostRefused, OSError) as error:
                    move, until = (check, status, conclusion), now_ms + POST_HOLD_MS
                    actions += refused_posts.take(state, move, error, self.held, until)
                    continue
                state.posted[check] = [status, conclusion]
                actions.append(f"posted {check} {status} on {state.head}")
        actions.append(f"attempted {len(moved)} check closes of {state.run} in {time.monotonic() - started:.3f} s")
        return actions

    def _output(self, state: State, check: str, status: str) -> Output:
        """Render the check units, coverage and grade link, preserving ungraded reasons and completed reports."""
        refs = list(state.units) if check == REQUIRED else state.gates.get(check, [])
        slots = [state.units[ref] for ref in refs]
        units = tuple(Unit(slot.kind, slot.key, tuple(slot.members)) for slot in slots)
        counted, named = release_gate.not_graded(state.ungraded if check == REQUIRED else {})
        title = f"{CLASSES[state.tier]} grade {status}{counted}"
        summary = f"{len(units)} units of {check} on {state.head} against {state.base}"
        if check == REQUIRED:
            summary += grade_coverage.text(state.units.values())
            summary += github_gate.text(state.outputs.get(github_gate.OUTPUT, {}))
        summary += unbuilt.lines(state.refusal, _checks(state)[check][1] == NEUTRAL, slots, state.loading)
        summary += missing_manifests([slot.key for slot in slots if slot.outcome == MISSING_MANIFEST])
        summary += removed_steps.line(state.left_out, "" if check == REQUIRED else check)
        summary += head_steps.line(name for unit in units if unit.kind == STATIC for name in unit.members)
        summary += release_gate.line(state.elsewhere, "" if check == REQUIRED else check) + named
        if check in (REQUIRED, UNIT_JOBS[0]):
            summary += expand_tests.unlisted_line(state.unlisted, state.manifest)
        if check == REQUIRED and state.merge_fallback:
            summary += unmerged(state.head, UNMERGED_TRIES)
        logs, unread = ((), "") if check == REQUIRED else failure_logs.read(self.objects, state.run, slots)
        summary += unread
        base = self.settings.reports
        page = f"{base}/grades/{state.head}" if base else f"{state.repo}/commit/{state.head}"
        report = unit_reports.report(self.objects, state, check, slots, base) if status == "completed" else None
        return Output(title, summary, units, state.run, state.grader, page, logs, report)


def _frame_required(tier: int, scope: str) -> tuple[str, ...]:
    if tier >= Priority.PROMOTION:
        return ()
    if tier == Priority.QUEUE:
        return QUEUE_REQUIRED
    return (*PULL_REQUIRED, *SCOPED.get(scope, ()), *PULL_MUTATION)


def frame(
    tier: Priority,
    tree: str,
    grader: str,
    gates: Mapping[str, tuple[Unit, ...]],
    authoritative: Sequence[str] = (),
    plant: bool = False,
) -> Plan:
    """Return a tier's plan: the lab's gates its `Gate — Required` rules require, and every other job they require as
    a gate without units, which passes, so only what the lab grades can turn the grade red.

    A pull request or hotfix grade runs with no test scope and requires the mutation jobs after the others under the
    mutation flag, as the rules do on a normal plan, so its mutation units grade under them. Only a plant pull
    request runs test units, so it is framed as a run of the full suite: its select scope reads full and it carries
    the jobs that scope requires, which the rules then demand of it. Each grades under each required job the units
    of every reusable workflow job it calls, which the expander files under the job, a slash and the called job, and
    names each authoritative gate it runs no unit of, which it posts as skipped; a merge group grade runs only the
    queue suite with no lost unit rerun; both keep the authoritative gates, which post as lab/<gate>; a promotion or
    backfill grade takes every lab gate, since those rules require no job by name, and lists none.
    """
    scope = "full" if tier == Priority.PULL_REQUEST and plant else "none"
    required = _frame_required(tier, scope)
    if tier >= Priority.PROMOTION:
        return Plan(tree, grader, dict(gates), required=required)
    listed = frozenset(authoritative)
    if tier == Priority.QUEUE:
        queued = {job: gates.get(job, ()) for job in (*required, FAIL_FAST, UNIT_JOBS[0])}
        return Plan(tree, grader, queued, frozenset(UNIT_JOBS[1:]), authoritative=listed, required=required)
    framed = {
        job: tuple(unit for key, units in gates.items() if key == job or key.startswith(f"{job}/") for unit in units)
        for job in required
    }
    idle = frozenset(gate for gate in authoritative if not framed.get(gate))
    return Plan(
        tree,
        grader,
        framed,
        outputs={"select": {"scope": scope}},
        flags=Flags(mutation="true"),
        idle=idle,
        authoritative=listed,
        required=required,
    )


@dataclass(frozen=True)
class StoredManifests:
    """Packed dependency manifests in the lab object store, one per dev commit under `objects.manifest_folder`; one
    nearer than the nearest stored is searched for once per first commit, off the scheduler pass unless another fetch
    is given, and stored once. The notes of the files test batches opened outside them sit under
    its `outside/<commit>/` folder, by the manifest commit their grade keyed on. `bases` keeps the last used ones
    unpacked, so a manifest is parsed once, by its fetch or its first read."""

    objects: Objects
    fetch: Nearest = field(default_factory=lambda: Background(Fetcher().nearest))
    bases: Bases = field(default_factory=Bases)
    search: Nearest = field(default_factory=lambda: Search(Fetcher().nearest))
    notes: Notes = field(default_factory=Notes)
    places: manifest_cache.RecordPlaces = field(default_factory=manifest_cache.RecordPlaces)

    def __call__(self, repo: str, commits: Sequence[str]) -> dict[str, Any] | None:
        """Return the manifest of the first commit that has one stored, with the notes of its commit merged into a copy
        of its test records, or of a nearer one the search fetched, which no note names yet; None when none has. Each
        commit's manifest key is looked up on its own, so a read never lists the whole folder. The answer shares its
        records with the kept manifest, so callers only read it."""
        slug = _slug(repo)
        folder = manifest_folder(slug)
        found = located(self.objects, self.fetch, slug, commits, self.places, holds=True)
        if found is None:
            return None
        commit, file = found
        if file is not None and isinstance(self.fetch, Background):
            self.fetch.let_go(slug, commit)
        base = self.bases(slug, commit, partial(self._unpacked, f"{folder}{commit}.json", file))
        return {**base} if file is not None else self.notes(self.objects, base, f"{folder}{NOTES}{base['commit']}/")

    def packed(self, repo: str, commits: Sequence[str]) -> tuple[bytes, list[Note]] | None:
        """Return the manifest file a call would read, not parsed, with its notes, or None when no commit has one."""
        return packed(self.objects, self.search, _slug(repo), commits, self.places)

    def _unpacked(self, path: str, packed: bytes | None = None) -> dict[str, Any]:
        """Return a fetched manifest unpacked, or the one stored at the path, its repeated values shared. The stored
        bytes are decoded in the call, so none of them stay in memory beside their text during the parse."""
        found = load(self.objects.read(path).decode()) if packed is None else parsed(packed)
        return UNPACK(shared_values(found))


def note_outside(objects: Objects, repo: str, commit: str, tests: Sequence[str], outside: Sequence[str]) -> None:
    """Write a batch's tests and the files it opened outside the manifest as one note of the repository's manifest
    commit, named by its content so the same batch and files write it once."""
    record: dict[str, object] = {"tests": tests, "outside": sorted(outside)}
    path = f"{manifest_folder(_slug(repo))}{NOTES}{commit}/{digest(record)}.json"
    objects.write_once(path, json.dumps(record).encode())


def stored_manifest(objects: Objects, unit: Unit) -> str:
    """Return the manifest a test or mutant unit's lease carries, a test unit's batch manifest or a mutant unit's
    traced test files, read from its unit key's place in the object store; empty for another kind of unit or a unit
    with none stored."""
    if unit.kind not in MANIFEST_KINDS:
        return ""
    path = unit_path(unit.kind, unit.key, "manifest")
    if path not in objects.keys(str(PurePosixPath(path).parent) + "/"):
        return ""
    return objects.read(path).decode()


def _unmutated(request: GradeRequest, error: Exception) -> dict[str, list[Unit]]:
    """Print why a head is graded without mutation units and return none."""
    cause = f"{type(error).__name__}: {git_auth.failure(error)}"
    print(f"no mutation units for {request.head} against {request.base}: {cause}", flush=True)
    return {}


class MirrorExpander:
    """Units of a head read from a git mirror with ls-tree and show, the mirror fetching a sha GitHub lacks from the
    lab remote. Only the mutation units use a temporary checkout of the head, since their builders read files from
    disk."""

    def __init__(
        self,
        node: Path,
        root: Path,
        toolchain: Toolchain,
        manifests: Manifests,
        verdicts: Verdicts,
        lab: Lab | None = None,
        auth: Callable[[str], Token] | None = None,
    ) -> None:
        self.reader: Callable[[Sequence[Unit]], Verdicts] | None = None
        self.auth = auth
        self.node = node
        self.root = root
        self.toolchain = toolchain
        self.image: Callable[[], str] = lambda: toolchain.image
        self.manifests = manifests
        self.verdicts = verdicts
        self.lab = lab
        self.served: tuple[str, ...] = ()
        self.builds = mutation_build.Builds()
        self.measured: Callable[[str], CutTimes] = lambda slug: CutTimes("", {})
        self._fetching = Lock()

    def _environment(self, repo: str) -> dict[str, str] | None:
        if self.auth is None or not repo.startswith(git_auth.GITHUB):
            return None
        return git_auth.environ(self.auth(repo))

    def _mirror(self, repo: str) -> Mirror:
        self.root.mkdir(parents=True, exist_ok=True)
        store = self.root / _slug(repo).replace("/", "--")
        return Mirror(self.node, store, repo, self.lab, environ=self._environment(repo), timeout_s=FETCH_TIMEOUT_S)

    def mirror(self, repo: str) -> Mirror:
        """Return the repository's git mirror, the public port a merge resolver reads it through."""
        return self._mirror(repo)

    def serve(self, repos: Iterable[str]) -> None:
        """Name the repositories whose remotes bundle asks, in this order, for a commit no store holds."""
        self.served = tuple(repos)

    def _git(self, mirror: Mirror, *argv: str) -> str:
        done = subprocess.run(["git", "-C", str(mirror.store), *argv], capture_output=True, text=True, check=True)
        return done.stdout

    @pass_times.step("files")
    def _files(self, mirror: Mirror, sha: str) -> dict[str, str]:
        """Return path to blob id of every file of a commit's tree."""
        listing = self._git(mirror, "ls-tree", "-r", "-z", sha)
        files: dict[str, str] = {}
        for entry in filter(None, listing.split("\0")):
            meta, path = entry.split("\t", 1)
            files[path] = meta.split()[2]
        return files

    @pass_times.step("workflows")
    def _workflows(self, mirror: Mirror, sha: str) -> dict[str, Any]:
        """Return each workflow file directly in a commit's workflow folder, parsed and keyed by file name the way
        scripts.ci_wiring.load reads a tree, for the reusable workflows a static job calls."""
        folder = WORKFLOW.parent.as_posix()
        files = {
            PurePosixPath(path).name: blob
            for path, blob in self._files(mirror, sha).items()
            if PurePosixPath(path).parent.as_posix() == folder and path.endswith((".yml", ".yaml"))
        }
        return {name: yaml.safe_load(text) or {} for name, text in self._contents(mirror, files).items()}

    @pass_times.step("dev_head")
    def _dev_head(self, repo: str, mirror: Mirror, branch: str = DEV) -> str:
        """Return the head of the repository's dev branch, or of the branch named, as the remote lists it, fetched into
        the mirror; git fails when the remote lists no such branch. A release step reads it from the refs it listed."""
        ref = f"refs/heads/{branch}"
        head = self._carrying(repo).get(ref) if ref_listing.sharing() else None
        if head is None:
            listing = subprocess.run(
                ["git", "ls-remote", "--exit-code", repo, ref],
                env=mirror.environ,
                capture_output=True,
                text=True,
                check=True,
                timeout=GROUPS_TIMEOUT_S,
            )
            head = listing.stdout.split()[0]
        mirror.fetch(head)
        return head

    def _on_dev(self, repo: str, path: str) -> str:
        """Return one file of dev's head, its fetch bound for the empty mirror a start fills, not for a pass."""
        mirror = replace(self._mirror(repo), timeout_s=START_FETCH_TIMEOUT_S)
        return self._git(mirror, "show", f"{self._dev_head(repo, mirror)}:{path}")

    def merge_base(self, repo: str, head: str) -> str:
        """Return the merge base of a head with the repository's dev branch head, both fetched into the mirror; git
        fails when the head shares no history with dev."""
        mirror = self._mirror(repo)
        dev = self._dev_head(repo, mirror)
        mirror.fetch(head)
        return self._git(mirror, "merge-base", head, dev).strip()

    def gate_base(self, repo: str, head: str, named: str) -> str:
        """Return the base a gate run named, or the dev revision main names as promoted when it named none, refusing a
        head that is no later dev commit."""
        mirror = self._mirror(repo)
        base = named or head_bases.promoted(
            self._git(mirror, "show", "-s", "--format=%B", self._dev_head(repo, mirror, "main"))
        )
        mirror.fetch(base)
        if head == base or not (self.dev_reaches(repo, head) and self.descends(repo, base, head)):
            raise ValueError(f"{head} is no dev head after the promoted revision {base}")
        return base

    def carried(self, repo: str, head: str) -> bool:
        """Return whether a branch or pull request head ref of the repository names the head, as the remote lists them
        within GROUPS_TIMEOUT_S. It leaves the mirror alone, so it may run beside a pass that fetches into it."""
        return head in self._carrying(repo).values()

    def _carrying(self, repo: str) -> Mapping[str, str]:
        """Return the head of every branch and pull request head ref by its name, listed once for all heads a release
        step starts. A listing that names no ref fails like one git refuses, since it says nothing about a head."""

        def read() -> dict[str, str]:
            refs = self._refs(repo, *CARRYING)
            if not refs:
                raise subprocess.CalledProcessError(2, ["git", "ls-remote", repo, *CARRYING], stderr="no ref listed")
            return refs

        return ref_listing.once(repo, read)

    def branches(self, repo: str) -> frozenset[str]:
        """Return the head of every branch the repository lists; git fails when it cannot list them within
        GROUPS_TIMEOUT_S. A pull request head ref counts for none, since a closed pull request keeps its own."""
        return self._listed(repo, "refs/heads/*")

    def _listed(self, repo: str, *refs: str) -> frozenset[str]:
        """Return the head of every ref the repository lists under the patterns, within GROUPS_TIMEOUT_S."""
        return frozenset(self._refs(repo, *refs).values())

    @pass_times.step("listing")
    def _refs(self, repo: str, *refs: str) -> dict[str, str]:
        """Return the head of every ref the repository lists under the patterns by its name."""
        argv = ["git", "ls-remote", repo, *refs]
        listing = subprocess.run(
            argv, env=self._environment(repo), capture_output=True, text=True, check=True, timeout=GROUPS_TIMEOUT_S
        )
        return {name: head for head, name in map(str.split, listing.stdout.splitlines())}

    @pass_times.step("reachable")
    def reachable(self, repo: str, head: str) -> bool:
        """Return whether a ref every node mirror fetches reaches the head: a branch or pull request head ref of the
        repository names it, or the dev branch head, fetched into the mirror, descends from it. The head itself is
        never fetched, since GitHub may no longer serve a head no ref reaches."""
        if self.carried(repo, head):
            return True
        mirror = self._mirror(repo)
        dev = self._dev_head(repo, mirror)
        return (
            subprocess.run(
                ["git", "-C", str(mirror.store), "merge-base", "--is-ancestor", head, dev],
                capture_output=True,
                timeout=GROUPS_TIMEOUT_S,
            ).returncode
            == 0
        )

    @pass_times.step("dev_reaches")
    def dev_reaches(self, repo: str, head: str) -> bool:
        mirror = self._mirror(repo)
        dev = self._dev_head(repo, mirror)
        mirror.fetch(head, timeout=GROUPS_TIMEOUT_S)
        return self.descends(repo, head, dev)

    def descends(self, repo: str, ancestor: str, head: str) -> bool:
        mirror = self._mirror(repo)
        result = subprocess.run(
            ["git", "-C", str(mirror.store), "merge-base", "--is-ancestor", ancestor, head],
            capture_output=True,
            timeout=GROUPS_TIMEOUT_S,
        )
        if result.returncode not in {0, 1}:
            raise subprocess.CalledProcessError(result.returncode, result.args)
        return result.returncode == 0

    @pass_times.step("groups")
    def groups(self, repo: str) -> frozenset[str]:
        """Return the head of every merge group ref the repository lists; git fails when it cannot list them within
        GROUPS_TIMEOUT_S."""
        return self._listed(repo, MERGE_GROUPS)

    def trusted(self, repo: str) -> frozenset[str]:
        """Return the runner trust list on the repository's dev branch."""
        return frozenset(validate_actors(json.loads(self._on_dev(repo, ACTORS))))

    def retries(self, repo: str) -> Policy:
        """Return the retry policy of the lab block of delivery.yaml on the repository's dev branch."""
        return policy(lab_block(self._on_dev(repo, DELIVERY)))

    def static_jobs(self, repo: str) -> frozenset[str]:
        """Return the gate id of every static job of the workflow on the repository's dev branch whose steps gate,
        read as `shadow.static_jobs` reads a tree."""
        mirror = self._mirror(repo)
        dev = self._dev_head(repo, mirror)
        workflow = self._git(mirror, "show", f"{dev}:{WORKFLOW.as_posix()}")
        return shadow.gate_ids(discover(workflow, reusable=self._workflows(mirror, dev)))

    def _exclusions(self, mirror: Mirror, grader: str, files: Mapping[str, str]) -> dict[str, str]:
        if static_exclusions.PATH not in files:
            return {}
        return static_exclusions.read(self._git(mirror, "show", f"{grader}:{static_exclusions.PATH}"))

    def _diffed(self, mirror: Mirror, request: GradeRequest, base: dict[str, str]) -> tuple[str, dict[str, str]]:
        """Return what a head's static units diff against: the merge base of the request's head and base with the
        files of its tree, or no merge base and the base's own files when the base is that merge base. Git fails
        when head and base share no history."""
        found = self._git(mirror, "merge-base", request.head, request.base).strip()
        if found == request.base:
            return "", base
        return found, self._files(mirror, found)

    @pass_times.step("expand")
    def expand(self, request: GradeRequest) -> Plan:
        """Return one unit per supported static gate outside the protected exclusion catalog, with Actions retaining
        authority for jobs with exclusions, keyed by the grader's tree and the files each gate reads at head and at the
        merge base of head and base, the unit job's test units of a plant pull request, merge group, promotion or
        backfill head and the mutation stats and mutant units of a hotfix, ordinary or plant pull request, promotion or
        backfill head,
        framed by the request's tier with the authoritative gates of the grader's delivery.yaml for a hotfix or pull
        request head, with the dev commit of the manifest its test units are keyed on. The wanted worker image is read
        once. The plan names the merge base when it is not the base itself. A request with a resolved test merge reads
        files, tree and unit keys from it, not the bare head, and diffs static units against its first parent, not the
        merge base of head and base. A promotion to main or a gate run's head builds no mutation unit, and a
        promotion's plan says whether it posts the gate of main."""
        mirror = self._mirror(request.repo)
        grader = request.head if request.tier >= Priority.PROMOTION else request.base
        reading = request.graded_commit or request.head
        for sha in dict.fromkeys((reading, request.base, grader)):
            mirror.fetch(sha)
        head, base = self._files(mirror, reading), self._files(mirror, request.base)
        if request.graded_commit:
            merge_base, diffed = self._graded_base(mirror, request.graded_commit)
            if request.tier < Priority.QUEUE:
                grader, base = merge_base, diffed
        else:
            merge_base, diffed = self._diffed(mirror, request, base)
        lab_inputs.require(request, grader, head if grader == request.head else base)
        since = merge_base or request.base
        has_tests = request.tier >= Priority.QUEUE or self._keyed_plant(mirror, request, since)
        pulls = not (has_tests or request.promotion or request.gate)
        pulled = self._pulled_mutation(mirror, request, head, since) if pulls else {}
        workflow = self._git(mirror, "show", f"{grader}:{WORKFLOW.as_posix()}")
        registry = json.loads(self._git(mirror, "show", f"{grader}:{REGISTRY.as_posix()}"))
        excluded = self._exclusions(mirror, grader, head if grader == request.head else base)
        toolchain = keyed(self.toolchain, self.image(), head)
        gates: dict[str, list[Unit]] = {}
        workflows = self._workflows(mirror, grader)
        discovered = discover(workflow, registry, workflows)
        left_out = removed_steps.names(request, discovered, base, head, partial(self._workflows, mirror, reading))
        listed = frozenset[str]()
        if request.tier < Priority.PROMOTION:
            listed = authoritative_gates(lab_block(self._git(mirror, "show", f"{grader}:{DELIVERY}")), request.tier)
            listed = frozenset(static_exclusions.authority(listed, excluded))
        own = head_steps.Commit(reading, head, partial(self._git, mirror), partial(self._workflows, mirror, reading))
        steps = head_steps.plan(request, discovered, (excluded, left_out), listed, own)
        tree, grader_tree = (self._git(mirror, "rev-parse", f"{sha}^{{tree}}").strip() for sha in (reading, grader))
        for gate in steps.graded:
            ids = gate_commit_ids(gate, request.graded_commit, request.head, request.base)
            files = within(head, gate.paths), within(diffed, gate.base_paths)
            inputs = StaticInputs(gate.name, *files, grader_tree, toolchain, ids)
            gates.setdefault(gate.job, []).append(Unit(STATIC, static_key(inputs), (gate.name,)))
        commit, times, unlisted = "", "", 0
        if has_tests:
            manifest, contents = self._manifest(mirror, request), self._contents(mirror, head)
            commit = manifest["commit"]
            listed_times: dict[str, float] = json.loads(contents.get(DURATIONS, b"{}"))
            times, measured = self.measured(_slug(request.repo))
            durations = {**listed_times, **measured}
            former = self._files(mirror, commit)
            joins = request.tier >= Priority.PROMOTION
            with kept_in(self.builds.walks):
                suite = expand_tests.units(manifest, contents, head, durations, toolchain, former, join=joins)
            listing = expand_tests.without_left_out_tests(manifest, contents)
            tests = self._tests(mirror, request, grader, listing, suite, contents, toolchain)
            gates.setdefault(UNIT_JOBS[0], []).extend(tests)
            if request.tier >= Priority.PROMOTION:
                unlisted = len(tests) - len(suite)
                gates.update(self._mutation(mirror, request, manifest, contents, request.base))
            elif request.plant:
                gates.update(self._plant_mutation(mirror, request, manifest, contents, since))
        gates.update(pulled)
        decided = release_gate.ready(listed, gates, discovered, steps.blocked)
        posts = decided and release_gate.flagged(
            request,
            mirror.fetch,
            partial(self._git, mirror),
            listed,
            lambda: (workflows, self._workflows(mirror, request.head)),
        )
        gates, elsewhere = release_gate.share(steps.held, gates, steps.left, listed if posts else None)
        plan = frame(
            request.tier,
            tree,
            grader,
            {job: tuple(units) for job, units in gates.items()},
            sorted(listed),
            request.plant,
        )
        ungraded = release_gate.ungraded(workflows, plan.gates)
        plan = replace(plan, left_out=left_out, elsewhere=elsewhere, posts_gate=posts, ungraded=ungraded)
        plan = replace(plan, manifest=commit, unlisted=unlisted, times=times)
        if request.gate or request.promotion:
            block = lab_block(self._git(mirror, "show", f"{grader}:{DELIVERY}"))
            delegated = github_gate.expected(workflows, authoritative_gates(block, Priority.PULL_REQUEST))
            if delegated:
                plan = replace(plan, outputs={**plan.outputs, github_gate.OUTPUT: dict.fromkeys(delegated, "pending")})
        return replace(plan, merge_base=merge_base, graded_commit=request.graded_commit)

    def _graded_base(self, mirror: Mirror, graded_commit: str) -> tuple[str, dict[str, str]]:
        """Return the first parent of a resolved test merge, already fetched into the mirror, and its files, which
        the merge's static units diff against."""
        parents = self._git(mirror, "rev-list", "--parents", "-n", "1", graded_commit).split()[1:]
        parent = parents[0] if parents else graded_commit
        return parent, self._files(mirror, parent)

    def bundle(self, sha: str) -> bytes | None:
        """Return the git bundle of a commit, excluding its first parent only, from the served repository's store
        under root that holds it, or None when none holds it and no served remote gives it. The bundle of a test
        merge so carries the head side its first parent does not reach and is prerequisite on that parent and on
        the fork point of the head, never on the head: a worker applies it before its node mirror holds the pushed
        head. A commit no store holds, as when a new pod began with an empty store, is fetched first. Git writes
        the bundle to standard output, so the call makes no file and needs no temp folder. The ref it bundles from
        is unique to the call, so two requests for the same commit at once never create or delete each other's
        ref."""
        store = self._holding(sha) or self._fetched(sha)
        if store is None:
            return None
        parents = subprocess.run(
            ["git", "-C", str(store), "rev-list", "--parents", "-n", "1", sha],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()[1:]
        ref = f"refs/lab-bundle/{uuid4().hex}"
        subprocess.run(["git", "-C", str(store), "update-ref", ref, sha], check=True, capture_output=True)
        try:
            return subprocess.run(
                ["git", "-C", str(store), "bundle", "create", "-", ref] + [f"^{parent}" for parent in parents[:1]],
                check=True,
                capture_output=True,
            ).stdout
        finally:
            subprocess.run(["git", "-C", str(store), "update-ref", "-d", ref], check=True, capture_output=True)

    def _holding(self, sha: str) -> Path | None:
        """Return the store under root that holds the commit, or None when none does."""
        if not self.root.is_dir():
            return None
        for store in sorted(self.root.iterdir()):
            found = subprocess.run(["git", "-C", str(store), "cat-file", "-t", sha], capture_output=True, text=True)
            if found.stdout.strip() == "commit":
                return store
        return None

    def _fetched(self, sha: str) -> Path | None:
        """Fetch a commit no store holds through the mirror of each served repository in turn, each fetch bound in
        time, and return the store that holds it, or None when no remote gave it. The stores are read again before
        each fetch and after the last, never the fetch's own answer: a commit that arrived although its fetch
        failed, as beside another writer's fetch of it, is found, and a fetch that brought no commit answers None.
        One request fetches at a time, so requests for one commit at once fetch it once."""
        with self._fetching:
            for repo in self.served:
                held = self._holding(sha)
                if held is not None:
                    return held
                with suppress(subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    self._mirror(repo).fetch(sha, timeout=merges.GIT_TIMEOUT)
            return self._holding(sha)

    def _tests(
        self,
        mirror: Mirror,
        request: GradeRequest,
        grader: str,
        manifest: dict[str, Any],
        suite: tuple[Unit, ...],
        contents: Mapping[str, bytes],
        toolchain: Toolchain,
    ) -> tuple[Unit, ...]:
        """Return every test batch of the head and one unit per test module of its tree that the manifest lists no test
        of, or for a merge group head the batches that hold a test its entries invalidate, unless the interaction rule
        sends the group to the whole suite, and one unit per such module its entries change."""
        if request.tier == Priority.PULL_REQUEST:
            return self._plant_tests(mirror, request, manifest, suite, contents, toolchain)
        if request.tier != Priority.QUEUE:
            with kept_in(self.builds.walks):
                return suite + expand_tests.missing_units(manifest, contents, suite, toolchain)
        group = self._group(mirror, request)
        verdicts = self.verdicts if self.reader is None else self.reader(suite)
        cached = {test for unit in suite if verdicts(unit.kind, unit.key) is not None for test in unit.members}
        limit = interaction.entry_limit(lab_block(self._git(mirror, "show", f"{grader}:{DELIVERY}")))
        chosen = interaction.decide(group, manifest, cached, limit)
        changed = (path for entry in group.entries for path, _, _ in entry)
        unlisted = expand_tests.unlisted_units(manifest, contents, changed, toolchain)
        if chosen == interaction.FULL:
            return suite + unlisted
        picked = chosen.union(map(expand_tests.module_of, chosen))
        return tuple(unit for unit in suite if picked.intersection(unit.members)) + unlisted

    def _plant_tests(
        self,
        mirror: Mirror,
        request: GradeRequest,
        manifest: dict[str, Any],
        suite: tuple[Unit, ...],
        contents: Mapping[str, bytes],
        toolchain: Toolchain,
    ) -> tuple[Unit, ...]:
        changed = {
            path for path, _, _ in dep_manifest.changes(mirror.store, request.base, request.head) if path in contents
        }
        listed = tuple(unit for unit in suite if any(test.partition("::")[0] in changed for test in unit.members))
        return listed + expand_tests.unlisted_units(manifest, contents, changed, toolchain)

    @pass_times.step("manifest")
    def _manifest(self, mirror: Mirror, request: GradeRequest) -> dict[str, Any]:
        """Return the dependency manifest of the nearest commit on the base's first parent chain that has one stored."""
        ancestry = self._git(mirror, "rev-list", "--first-parent", request.base).split()
        manifest = self.manifests(request.repo, ancestry)
        if manifest is None:
            raise ValueError(f"no dependency manifest at or before {request.base}")
        return manifest

    def list_reader(self, request: GradeRequest) -> Callable[[], object]:
        """Fetch the base of a waiting head and return the read of the manifest its start will ask for, which fetches
        nothing into the mirror and so may run beside the pass."""
        mirror = self._mirror(request.repo)
        mirror.fetch(request.base)
        return partial(settled, partial(self._manifest, mirror, request))

    @pass_times.step("mutation")
    def _mutation(
        self,
        mirror: Mirror,
        request: GradeRequest,
        manifest: dict[str, Any],
        contents: Mapping[str, bytes],
        since: str,
        stats: mutation_build.Stats | None = None,
    ) -> dict[str, list[Unit]]:
        """Return one mutant unit per function the graded commit, the resolved test merge or else the head, changes
        against since and one stats unit per test file its mutant units trace, built in a temporary checkout of that
        commit: the files present there that hold a manifest test running such a function, the test modules the
        manifest lists no test of and the test modules it changes against since. Every mutant unit carries those files
        as its manifest, a JSON list, and the hash of each such changed test module enters its key with the unlisted
        test hashes; none when it changes no function of a measured Python file."""
        reading = request.graded_commit or request.head
        with self._checkout(mirror, reading) as root, kept_in(self.builds.walks):
            found = mutation_build.units(root, manifest, contents, since, reading, stats or self.builds.in_place)
        return {job: list(units) for job, units in zip((STATS_JOB, MUTANT_JOB), found, strict=True) if units}

    def _pulled_mutation(
        self, mirror: Mirror, request: GradeRequest, head: Mapping[str, str], since: str
    ) -> dict[str, list[Unit]]:
        """Return the mutation units of a hotfix or ordinary pull request head, or none, with the cause printed, when
        they cannot be built: no dependency manifest on the base's first parent chain, its fetch still running or
        unanswered, or an error that would leave any other head unexpanded, so mutation never leaves the head
        unexpanded. The service prepares them beside the pass and raises Preparing until they are there. A head whose
        changed files hold none the mutation may read has none and waits for nothing."""
        if (found := self.builds.found(request)) is not None:
            return found
        if not mutation_build.may_mutate(mirror.store, since, request.graded_commit or request.head):
            return {}
        if self.builds.beside and isinstance(self.manifests, StoredManifests):
            return self.builds.prepare(request, partial(self._apart, mirror, request, head, since))
        try:
            manifest = self._manifest(mirror, request)
        except MUTATION_BUILD_ERRORS as error:
            return _unmutated(request, error)

        def build(stats: mutation_build.Stats) -> dict[str, list[Unit]]:
            try:
                return self._mutation(mirror, request, manifest, self._contents(mirror, head), since, stats)
            except MUTATION_BUILD_ERRORS as error:
                return _unmutated(request, error)

        return self.builds.prepare(request, build)

    def _apart(
        self, mirror: Mirror, request: GradeRequest, head: Mapping[str, str], since: str, stats: mutation_build.Stats
    ) -> dict[str, list[Unit]]:
        """Return what `_pulled_mutation` describes, its manifest looked up on this thread, which waits for GitHub
        within the search's limit, and parsed in a child; none, before that search, when the head changes no function
        mutants come from."""
        reading = request.graded_commit or request.head
        try:
            with self._checkout(mirror, reading) as root, kept_in(self.builds.walks):
                if not mutation_build.mutates_apart(root, since, reading):
                    return {}
                with pass_times.part("manifest search"):
                    ancestry = self._git(mirror, "rev-list", "--first-parent", request.base).split()
                    held = cast("StoredManifests", self.manifests).packed(request.repo, ancestry)
                if held is None:
                    raise ValueError(f"no dependency manifest at or before {request.base}")
                found = mutation_build.units_apart(root, mirror.store, head, held, since, reading, stats)
        except MUTATION_BUILD_ERRORS as error:
            return _unmutated(request, error)
        return {job: list(units) for job, units in zip((STATS_JOB, MUTANT_JOB), found, strict=True) if units}

    def _keyed_plant(self, mirror: Mirror, request: GradeRequest, since: str) -> bool:
        """Whether the request is a plant pull request head with a unit keyed on the dependency manifest."""
        from scripts.ci_lab.expand_mutation import needs_manifest

        plant = request.plant and request.tier == Priority.PULL_REQUEST
        return plant and needs_manifest(self._checkout(mirror, request.head), since, request.head)

    def _plant_mutation(
        self, mirror: Mirror, request: GradeRequest, manifest: dict[str, Any], contents: Mapping[str, bytes], since: str
    ) -> dict[str, list[Unit]]:
        """Return the mutation units of a plant pull request head from the manifest and file contents its test units
        read, or none, with the error printed, when building them raises one that would leave any other head
        unexpanded, so the plant keeps its test units."""
        try:
            return self._mutation(mirror, request, manifest, contents, since)
        except MUTATION_BUILD_ERRORS as error:
            return _unmutated(request, error)

    @contextmanager
    def _checkout(self, mirror: Mirror, sha: str) -> Generator[Path]:
        """Yield a temporary worktree of a commit cut from the mirror's store under the mirror root, removed on exit."""
        folder = Path(tempfile.mkdtemp(dir=self.root))
        try:
            with pass_times.part("checkout"):
                self._git(mirror, "worktree", "add", str(folder), sha)
            yield folder
        finally:
            with pass_times.part("checkout removed"):
                shutil.rmtree(folder)
                self._git(mirror, "worktree", "prune")

    def _group(self, mirror: Mirror, request: GradeRequest) -> interaction.Group:
        """Return a merge group head: its changes against the base and those of each entry, one first parent commit
        each."""
        span = f"{request.base}..{request.head}"
        entries = tuple(
            tuple(dep_manifest.changes(mirror.store, f"{entry}^", entry))
            for entry in self._git(mirror, "rev-list", "--first-parent", span).split()
        )
        changes = tuple(dep_manifest.changes(mirror.store, request.base, request.head))
        pyproject = ci_select.pyproject_reaches_tests(mirror.store, request.base, request.head)
        return interaction.Group(changes, entries, pyproject)

    @pass_times.step("contents")
    def _contents(self, mirror: Mirror, files: Mapping[str, str]) -> dict[str, bytes]:
        return mutation_build.contents(mirror.store, files)


def _shadow_observer(
    scheduler: Scheduler, sources: shadow.Sources, repository: str, sink: metrics.Sink
) -> Callable[[Mapping[str, Any]], None]:
    """Return the observer that folds each completed check of the repository into a shadow recorder on the
    scheduler's records, objects and registry, writing its lab_shadow rows to sink; a check of another repository is
    left unrecorded."""
    recorder = shadow.Shadow(scheduler.client, scheduler.objects, sink, scheduler.registry, sources)
    compared = _slug(repository).removesuffix(".git")

    def observe(check: Mapping[str, Any]) -> None:
        if _slug(check["repository"]["html_url"]) == compared:
            recorder.observe(check)

    return observe


def build(environ: Mapping[str, str], client: Any, objects: Objects, consumer: Consumer) -> Scheduler:
    """Return the service's scheduler over its clients, trusting the runner trust list of the
    repository's dev, serving the repositories the environment lists or else that one repository, its mirrors
    falling back to the lab remote the environment names. Once `AGENTIHOOKS_LAB_APP` names the lab's GitHub App, its
    bus inbox hands each completed check of the repository to a shadow recorder on the scheduler's registry, whose
    lab_shadow rows reach the ClickHouse metrics writer the environment names; without it completed checks are
    acknowledged unrecorded."""
    toolchain = Toolchain(sys.version.split()[0], {}, "", "", environ.get(IMAGE, ""), {})
    node, root = Path(environ[contract.GIT_MIRROR]), Path(environ[MIRROR_STORE])
    credentials: dict[str, GitHubAppAuth] = {}

    def auth(repo: str) -> Token:
        if repo not in credentials:
            credentials[repo] = GitHubAppAuth(f"github.com/{_slug(repo)}", permissions={"contents": "read"})
        return credentials[repo]

    store = verdict_bus.opened(environ, client, objects)
    expander = MirrorExpander(node, root, toolchain, StoredManifests(objects), store.get, lab(environ), auth=auth)
    expander.reader, expander.image = store.reader, shared(environ)
    checks: dict[str, Poster] = {}

    def poster(repo: str) -> Poster:
        if repo not in checks:
            checks[repo] = Checks(repo, registry=scheduler.registry)
        return checks[repo]

    inbox = BusInbox(consumer, beside=True)
    hotfixes, pods = control.Priorities(client, _now_ms), worker_pods(environ)
    resolve_merges = merges.Background(merges.Resolver(expander.mirror))
    ports = Ports(
        inbox,
        expander,
        poster,
        hotfixes,
        pods,
        stale_heads.OpenHeads(stale_heads.app, expander.branches),
        resolve_merges,
        expander.bundle,
        ahead=resolve_merges.ask,
        open_pulls=open_pulls.OpenPulls(),
        packages=loads.Packages(expander.mirror),
        gate_results=github_gate.Background(),
    )
    repository = environ[REPOSITORY]
    listing = environ.get(contract.SERVED_REPOSITORIES, "")
    expander.serve(named(listing, repository))
    listed = served(listing, repository)
    retries, reports = answered(expander.retries, repository), unit_reports.address(environ.get(contract.LAB_URL, ""))
    settings = Settings(answered(expander.trusted, repository), retries=retries, served=listed, reports=reports)
    scheduler = Scheduler(client, objects, ports, settings)
    scheduler.store = store
    expander.measured = scheduler.times.cut
    scheduler.reap_hold = ReapHold(LEASE_TTL_MS)
    scheduler.image = OwnImage(pod_images(pods), environ.get("HOSTNAME", ""))
    scheduler.builds = expander.builds = mutation_build.Builds(beside=True, walks=root / "walks")
    scheduler.reach = reach.Reach(beside=True)
    scheduler.lists_ahead = Ahead(expander.list_reader)
    scheduler.counting = Beside()
    scheduler.reconciliation.beside = True
    app = environ.get(shadow_report.LAB_APP)
    if app:
        sources = shadow.Sources(answered(expander.static_jobs, repository), app)
        inbox.observe = _shadow_observer(scheduler, sources, repository, memory_sink.opened(environ))
    return scheduler


def serve(
    scheduler: Scheduler,
    relaying: Relaying,
    interval_s: float,
    passes: int,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    grace_s: float = redis_grace.DEFAULT_GRACE_S,
) -> int:
    """Run passes every interval, forever when passes is zero, ticking the relay after each pass and printing each
    action of both; a store or verdict index error ends only its pass, which prints one line naming the pass and the
    error, and the next pass runs on schedule. A slow pass also prints the line of `pass_times`, before that error. Once
    store errors have failed every pass for grace_s seconds, print one line naming that window and return 1; return 0
    when the passes run out."""
    from scripts.storage.errors import StoreError

    outage = redis_grace.Outage(grace_s, clock)
    ticks = (lambda: scheduler.tick(int(clock() * 1000)), pass_times.step("relay")(relaying.tick))
    done = 0
    while passes == 0 or done < passes:
        try:
            with pass_times.reported(memory=True):
                for tick in ticks:
                    actions = tick()
                    with pass_times.part("print"):
                        for action in actions:
                            print(action, flush=True)
            outage.ended()
        except StoreError as error:
            if not outage.tolerated():
                print(f"exiting past the {grace_s:g}s store grace window: {type(error).__name__}: {error}", flush=True)
                return 1
            print(f"pass {done + 1} skipped on {type(error).__name__}: {error}", flush=True)
        except verdict_bus.VerdictsUnreachable as error:
            outage.ended()
            print(f"pass {done + 1} skipped: {error}", flush=True)
        done += 1
        sleep(interval_s)
    return 0


def listen(
    scheduler: Scheduler,
    leases: Leases,
    routes: lease_api.ControlRoutes,
    clock: Callable[[], int],
    ports: tuple[int, int, int],
    mirror: Path | None = None,
) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer, ThreadingHTTPServer]:
    """Index the live grades by head, bind the lease, capacity, grades, control and metrics routes, then start the
    first load build.
    Both capacity ports serve the same cached load, refreshed by the metrics serve loop after REFRESH_MS; no read waits
    for a build, so before the first one finishes capacity answers 503 and a scrape the registry alone. Grade and flake
    row reads remain per request. Each scrape observes load and mirror ages. The caller runs each serve_forever.
    """
    scheduler.index_heads()
    latest = metrics.Latest(scheduler.load, clock, REFRESH_MS)

    def scrape() -> Load | None:
        if mirror is not None:
            metrics.observe_mirror(scheduler.registry, mirror, clock())
        built = latest.peek()
        if built is None:
            return None
        load, built_ms = built
        metrics.observe_age(scheduler.registry, built_ms, clock())
        return load

    def capacity() -> Load | None:
        built = latest.peek()
        return None if built is None else built[0]

    api, steering, exposition = ports
    bundler = scheduler.ports.bundle if scheduler.ports.bundle is not None else lease_api.unbundled
    lease = partial(lease_api.answer, leases, Uploads(scheduler.objects), bundler=bundler)

    def asked(method: str, query: str, raw: bytes) -> lease_api.Reply:
        return loads.respond(scheduler.client, clock(), method, query, raw)

    port = service.Routes(lease, capacity, scheduler.grades_of, asked)
    stored = partial(unit_reports.read, scheduler.objects)
    graded = partial(service.graded, scheduler.grades_of)
    servers = (
        service.serve("", api, port),
        lease_api.serve_control("", steering, replace(routes, flakes=partial(flakes.week, scheduler.objects, clock))),
        metrics.serve("", exposition, scrape, scheduler.registry, latest.refresh, stored, graded),
    )
    latest.start()
    return servers


def _now_ms() -> int:
    """Return the wall clock in milliseconds."""
    return int(time.time() * 1000)


def storage(environ: Mapping[str, str], limits: Mapping[str, Any] | None = None) -> S3Objects:
    """Return the lab objects in the MinIO bucket the environment names, through an S3 client that signs worker
    upload URLs with SigV4 over the host alone, so a worker PUT may carry any Content-Type, within botocore limits."""
    import boto3  # pyright: ignore[reportMissingTypeStubs]
    from botocore.config import Config  # pyright: ignore[reportMissingTypeStubs]

    s3: Any = boto3.client(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        "s3",
        endpoint_url=environ[MINIO_ENDPOINT],
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, **copy.deepcopy(limits or {})),
        aws_access_key_id=environ[MINIO_ACCESS_KEY],
        aws_secret_access_key=environ[MINIO_SECRET_KEY],
    )
    return S3Objects(s3, environ[MINIO_BUCKET], "")


def _run_service(environ: Mapping[str, str], interval_s: float, passes: int) -> int:
    from scripts.ci_lab import lab_records, relay
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    sys.setswitchinterval(SWITCH_INTERVAL_S)
    _ = load_runtime(Path(environ[contract.RUNTIME_CONFIG]))
    grace_s = float(environ.get(REDIS_GRACE) or redis_grace.DEFAULT_GRACE_S)
    client = lab_records.reached(partial(lab_records.opened, environ), grace_s)
    objects = storage(environ)
    heads = open_bus(replace(BusConfig.from_environ(environ), provision=False)).lab_heads
    scheduler = build(environ, client, objects, heads.consumer(DURABLE, SUBJECT))
    relaying = relay.build(environ, scheduler, heads.consumer(relay.DURABLE, relay.SUBJECT))
    if environ.get(REINDEX_ON_START) == "true":
        print(f"reindexed {lab_records.reached(scheduler.store.reindex, grace_s)} verdicts", flush=True)
    manifests = partial(stored_manifest, storage(environ, LEASE_STORE_LIMITS))
    leases = Leases(
        scheduler.queue,
        LEASE_TTL_MS,
        _now_ms,
        lambda ms: time.sleep(ms / 1000),
        LEASE_POLL_MS,
        scheduler.ports.pods,
        manifests,
        shared(environ),
        pod_images(scheduler.ports.pods),
        scheduler.settings.retention_ms,
    )
    routes = lease_api.ControlRoutes(client, environ.get(contract.CONTROL_TOKEN, ""), _now_ms)
    ports = (contract.SCHEDULER_PORT, contract.CONTROL_PORT, contract.METRICS_PORT)
    listening = partial(listen, scheduler, leases, routes, _now_ms, ports, Path(environ[contract.GIT_MIRROR]))
    for server in lab_records.reached(listening, grace_s):
        Thread(target=server.serve_forever, daemon=True).start()
    return serve(scheduler, relaying, interval_s, passes, time.time, time.sleep, grace_s=grace_s)


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run the scheduler service from its mounted runtime config: the lease API, capacity and grades on the scheduler
    port, the control routes on the control port, metrics on the metrics port and a pass every interval."""
    from scripts.ci_lab import cache

    parser = argparse.ArgumentParser(prog="python -m scripts.ci_lab scheduler")
    parser.add_argument("--interval", type=float, default=INTERVAL_S)
    parser.add_argument("--passes", type=int, default=0)
    parser.add_argument("--require-cache-policy", action="store_true")
    arguments = parser.parse_args(argv)
    missing = [name for name in GITHUB_APP_SETTINGS if not environ.get(name)]
    if missing:
        print(f"ci-lab scheduler refuses to start: {', '.join(missing)} not set", file=sys.stderr)
        return 1
    try:
        return cache.run(
            partial(_run_service, interval_s=arguments.interval, passes=arguments.passes),
            environ,
            required=arguments.require_cache_policy,
        )
    except cache.PolicyError as exc:
        print(f"ci-lab scheduler refuses cache policy: {exc}", file=sys.stderr)
        return 1
