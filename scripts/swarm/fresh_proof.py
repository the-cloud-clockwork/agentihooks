"""A fix is done only when a session started after its release shows it, checked by code.

A fix task names one check registered here. Closing it registers the fix as pending until a receipt exists. Only the
session start path writes a receipt: a freshly started session whose start is strictly later than the moment its
agentihooks source moved to the running revision, whose revision contains the fix's merge, runs the registered check
and records what it observed. No command, agent, master or operator writes a receipt.
"""

import copy
import json
import math
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from scripts.swarm import hash_pages
from scripts.swarm.store import ROOT

FIELD = "fresh_check"
PENDING = f"{ROOT}:fresh-proof:pending"
RECEIPTS = f"{ROOT}:fresh-proof:receipts"
FRESH = "fresh"
STARTUP = "startup"
SOURCE = Path(__file__).resolve().parents[2]
PULL_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)$")
COMMIT_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/commit/([0-9a-f]{40})$")
REMOTE_RE = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$")
REFLOG_RE = re.compile(r"\{(\d+)\}")
HISTORY = 5000
WAITS = "it waits for a session started after its release to show its fix check {check}"
Runner = Callable[..., Any]


@dataclass(frozen=True)
class Runtime:
    repo: str
    revision: str
    published_ms: int


def _delivery_week() -> bool:
    from scripts.swarm import delivery_week

    pulls: list[dict[str, Any]] = [
        {
            "url": f"u{n}",
            "createdAt": "2026-12-07T00:00:00Z",
            "mergedAt": "2026-12-07T02:00:00Z",
            "commits": {"totalCount": 1, "nodes": [{"commit": {"oid": f"s{n}"}}]},
            "timelineItems": {"totalCount": 0, "nodes": []},
        }
        for n in range(3)
    ]
    runs: list[dict[str, Any]] = [
        {"id": n * 10 + k, "event": "pull_request", "head_branch": "b", "head_sha": f"s{n}", "run_attempt": 1}
        | {"created_at": "2026-12-07T01:00:00Z"}
        for n, count in enumerate((1, 1, 7))
        for k in range(count)
    ]
    report = delivery_week.compute(pulls, runs, datetime(2026, 12, 7, tzinfo=UTC))
    return (
        report["median_runs_per_merge"] == 1
        and report["merged"] == 3
        and math.isclose(report["median_hours_open"], 2.0)
    )


def _feature_restriction() -> bool:
    from scripts.swarm import change_class

    feature = {"territory": ["scripts/tick/steps"], "claimed_by": ""}
    fix = {**feature, "change": "fix"}
    return (
        change_class.held(feature, False) and not change_class.held(fix, False) and not change_class.held(feature, True)
    )


def _receipt_rule() -> bool:
    published = Runtime("o/r", "abc", 1000)
    return not admits(published, 1000) and admits(published, 1001)


def _hold_expiry() -> bool:
    from scripts.swarm import hold_expiry

    spec = hold_expiry.HoldSpec("probe", "median_hours_open", hold_expiry.DOWN)
    return hold_expiry.judged(spec, 10.0, 10.0) == hold_expiry.RETIRED and hold_expiry.judged(spec, 10.0, 4.0) == (
        hold_expiry.KEPT
    )


def _root_slot_count() -> bool:
    from types import SimpleNamespace

    from scripts.swarm import admission_view, readiness
    from scripts.swarm.health import focus_check
    from scripts.swarm.store import SwarmConfig

    rows: list[dict[str, Any]] = [
        {"id": f"w{n}", "phase": "p1", "state": "open", "lane": "eng", "hive": readiness.ROOT} for n in range(3)
    ]
    doc: dict[str, Any] = {
        "tasks": rows,
        "phases": [{"id": "p1"}],
        "freezes": [{"verb": "freeze", "target": "tasks/w2"}],
    }
    reads: list[str] = []

    def config(slug: str) -> SwarmConfig:
        return SwarmConfig(slug, "/repo", 1, 1)

    def tasks_where(slug: str, **filters: Any) -> list[dict[str, Any]]:
        return rows if filters.get("pinned") else []

    def judged(slug: str, target: str) -> Any:
        reads.append(target)
        return focus_check.read(doc, f"focus/{target}", "", 0, slug)

    view = admission_view.Narrow(
        lambda: cast(Any, SimpleNamespace(config=config)),
        SimpleNamespace(tasks_where=tasks_where, focus_verdicts=judged),
        cast(Any, None),
        claims=lambda store, slug: lambda task_id: False,
        admitting=lambda store, slug, config, found: lambda task: True,
    )
    return view.waiting("probe", lambda: []) == 2 and len(reads) == 1


def _hive_start_probe() -> bool:
    """Whether a first start probe reading with a pod not ready leaves the scratch lease for a passing retry to free."""
    from types import SimpleNamespace

    from scripts.hive import rollout

    labels = {"matchLabels": {"app": "probe"}}
    owner = [{"uid": "set"}]
    leases: list[dict[str, Any]] = [{"metadata": {}, "spec": {"holderIdentity": "probe"}}]
    readings = ["False"]

    def request(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if "/leases/" in path:
            if body is not None:
                leases.append(body)
            return copy.deepcopy(leases[-1])
        if "/replicasets" in path:
            revision = {rollout.REVISION_ANNOTATION: "1"}
            return {
                "items": [{"metadata": {"uid": "set", "ownerReferences": [{"uid": "hive"}], "annotations": revision}}]
            }
        if "/pods" in path:
            ready = readings.pop() if readings else "True"
            status = {
                "phase": "Running",
                "conditions": [{"type": "Ready", "status": ready}],
                "containerStatuses": [{"ready": True}],
            }
            return {"items": [{"metadata": {"name": "worker", "ownerReferences": owner}, "status": status}]}
        counts = dict.fromkeys(("observedGeneration", "updatedReplicas", "readyReplicas", "availableReplicas"), 1)
        metadata = {"uid": "hive", "generation": 1, "annotations": {rollout.REVISION_ANNOTATION: "1"}}
        return {"metadata": metadata, "spec": {"replicas": 1, "selector": labels}, "status": counts}

    def released() -> bool:
        try:
            rollout.release(cast(Any, SimpleNamespace(request=request)), "n", "l", "probe", "n", "w", 0.01)
        except RuntimeError:
            return False
        return not leases[-1]["spec"]["holderIdentity"]

    return not released() and released()


def _fast_to_dev(package: Path = SOURCE / "profiles" / "package") -> bool:
    """Whether the shipped branch model holds the rule Fast to dev, gate at main and the tiers rule derives from it."""
    title = "Fast to dev, gate at main"
    model = (package / "manifestos" / "CI-MANIFESTO.md").read_text(encoding="utf-8")
    tiers = (package / "rules" / "delivery-tiers.md").read_text(encoding="utf-8")
    return f"\n### {title}\n" in model.partition("\n## 3. ")[2].partition("\n## ")[0] and title in tiers


def _load_shard_median_ratio(source: Path = SOURCE) -> bool:
    from tempfile import TemporaryDirectory

    import yaml

    from scripts import ci_load_ratio
    from tests.ledger_load import median, shard

    load: Any = shard
    aggregate: Any = median
    steps = yaml.safe_load((source / ".github/workflows/hierarchy-cpu.yml").read_text())["jobs"]["grade"]["steps"]
    wired = any(
        "tests.ledger_load.median --pairs load-evidence/load-pair-{1,2,3,4,5}" in step.get("run", "")
        and step.get("if") == "${{ !cancelled() }}"
        for step in steps
    )
    failed = any(
        step.get("env", {}).get("LOAD_RESULT") == "${{ needs.load.result }}"
        and '[[ "$LOAD_RESULT" == success ]]' in step.get("run", "")
        for step in steps
    )
    history = json.loads(load.HISTORY.read_text())
    alone = load.pairs(history, "alone")[0][0]
    base = {"seconds": 90.0, **alone, "cpu_ms_per_request": 30.0, "problems": [], "breaches": []}
    noisy = ([1.000, 0.994, 0.907, 0.999, 1.264], [1.113, 0.982, 0.995, 1.013, 1.005])
    with TemporaryDirectory() as folder:
        folders = [Path(folder) / str(number) for number in range(5)]
        for path in folders:
            path.mkdir()
        for ratios in noisy:
            for path, ratio in zip(folders, ratios, strict=True):
                logs = {
                    name: json.dumps({**base, "cpu_ms_per_request": 30.0 * ratio if name == "head" else 30.0})
                    for name in load.RUNS
                }
                if load.grade(logs, history)[0]:
                    return False
                for name, log in logs.items():
                    (path / f"{name}.log").write_text(log)
            if aggregate.grade(folders, history)[0]:
                return False
    return (
        wired
        and failed
        and bool(ci_load_ratio.grade([1.15] * 5, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4 + [None], 1.1))
    )


def _ledger_life_leftovers() -> bool:
    from tempfile import TemporaryDirectory

    from hooks.context import keep_going
    from scripts.swarm_ledger.repository import sqlite

    stores: Any = sqlite
    hook: Any = keep_going
    summary = {key: None for key in stores.SUMMARY_KEYS if key not in ("created_at", "arrived_at")}
    boundary = json.dumps({"type": "system", "subtype": hook.BOUNDARY})
    with TemporaryDirectory() as folder:
        ledgers = stores.SQLiteLedgerRepository(Path(folder) / stores.DATABASE)
        with ledgers.connect() as connection, connection:
            connection.execute(stores.INSERT, ("old", 1, 1, "", json.dumps(summary), 1))
        rows = ledgers.list_summaries()
        transcript = Path(folder) / "session.jsonl"
        transcript.write_text(f"unreadable {hook.BOUNDARY}\n{boundary}\n")
        return [row["created_at"] for row in rows] == [None] and hook._own_boundary(transcript, 0)


CHECKS: dict[str, Callable[[], bool]] = {
    "delivery-week-median": _delivery_week,
    "fast-to-dev-rule": _fast_to_dev,
    "feature-restriction": _feature_restriction,
    "fresh-receipt-rule": _receipt_rule,
    "hive-rollout-start-probe": _hive_start_probe,
    "hold-expiry-verdict": _hold_expiry,
    "ledger-life-leftovers": _ledger_life_leftovers,
    "root-slot-count-one-gate-read": _root_slot_count,
    "load-shard-median-ratio": _load_shard_median_ratio,
}


def admits(runtime: Runtime, started_ms: int) -> bool:
    """Whether a session that started at the moment may prove fixes in the runtime: strictly after it went live."""
    return started_ms > runtime.published_ms


def field_key(slug: str, task_id: str) -> str:
    return f"{slug}/{task_id}"


def _git(source: Path, args: list[str], run: Runner) -> str:
    done = run(["git", "-C", str(source), *args], capture_output=True, text=True, timeout=20)
    return done.stdout.strip() if done.returncode == 0 else ""


def runtime(source: Path = SOURCE, run: Runner = subprocess.run) -> Runtime | None:
    """The repository, revision and go live moment of the agentihooks source this process runs from."""
    revision = _git(source, ["rev-parse", "HEAD"], run)
    moved = REFLOG_RE.search(_git(source, ["reflog", "-1", "--date=unix", "--format=%gd", "HEAD"], run))
    remote = REMOTE_RE.search(_git(source, ["remote", "get-url", "origin"], run))
    if not (revision and moved and remote):
        return None
    return Runtime(remote.group(1).lower(), revision, int(moved.group(1)) * 1000)


def contains(source: Path, found: Runtime, pr_url: str, run: Runner = subprocess.run) -> bool:
    """Whether the runtime revision holds the fix: the landed commit its url names, not reverted since, or a pull
    request's squash merge into dev, with more commits whose subject ends with its number than reverts of them."""
    if commit := COMMIT_RE.match(pr_url or ""):
        sha = commit.group(2)
        reverted = ["log", "-1", "--fixed-strings", f"--grep=This reverts commit {sha}", "--format=%H", found.revision]
        held = _git(source, ["merge-base", sha, found.revision], run) == sha
        return commit.group(1).lower() == found.repo and held and not _git(source, reverted, run)
    pull = PULL_RE.match(pr_url or "")
    if pull is None or pull.group(1).lower() != found.repo:
        return False
    mark = f"(#{pull.group(2)})"
    args = ["log", "-n", str(HISTORY), "--fixed-strings", f"--grep={mark}", "--format=%s", found.revision]
    subjects = _git(source, args, run).splitlines()
    reverts = sum(subject.startswith("Revert") and mark in subject for subject in subjects)
    merges = sum(subject.endswith(mark) and not subject.startswith("Revert") for subject in subjects)
    return merges > reverts


def _load(raw: Any) -> dict[str, Any]:
    return json.loads(raw) if raw else {}


def passed(redis: Any, slug: str, task: dict[str, Any]) -> bool:
    """Whether a receipt shows the task's check passing in a session started after its release."""
    receipt = _load(redis.hget(RECEIPTS, field_key(slug, task["id"])))
    return bool(
        receipt.get("passed")
        and receipt.get("check") == task.get(FIELD)
        and receipt.get("pr_url") == task.get("pr_url")
        and int(receipt.get("started_ms", 0)) > int(receipt.get("published_ms", 0))
    )


def require(redis: Any, slug: str, task: dict[str, Any]) -> str:
    """Why the fix may not close yet, registering it as pending; empty when it is not a fix or its receipt passed."""
    from scripts.swarm import change_class

    if change_class.classify(task) != change_class.FIX:
        return ""
    check = task.get(FIELD) or ""
    if check not in CHECKS:
        return f"a fix closes only on a registered fresh session check: set {FIELD}= one of {', '.join(sorted(CHECKS))}"
    if passed(redis, slug, task):
        return ""
    entry = {"slug": slug, "task": task["id"], "check": check, "pr_url": task.get("pr_url", "")}
    redis.hset(PENDING, field_key(slug, task["id"]), json.dumps(entry))
    return f"tasks/{task['id']} {WAITS.format(check=check)}"


def _observe(check: str) -> bool:
    try:
        return CHECKS[check]() is True
    except Exception:
        return False


def record(
    redis: Any,
    session: str,
    kind: str,
    started_ms: int,
    source: Path = SOURCE,
    run: Runner = subprocess.run,
) -> list[dict[str, Any]]:
    """At a session start, write a receipt for every pending fix this fresh session can prove."""
    pending: dict[str, str] = hash_pages.fields(redis, PENDING) if kind == STARTUP else {}
    found = runtime(source, run) if pending else None
    if found is None or not admits(found, started_ms):
        return []
    written: list[dict[str, Any]] = []
    for key, raw in pending.items():
        entry = _load(raw)
        if entry.get("check") not in CHECKS or not contains(source, found, entry.get("pr_url", ""), run):
            continue
        receipt = {
            **entry,
            "revision": found.revision,
            "published_ms": found.published_ms,
            "session": session,
            "started_ms": started_ms,
            "passed": _observe(entry["check"]),
            "at": int(time.time() * 1000),
        }
        redis.hset(RECEIPTS, key, json.dumps(receipt))
        if receipt["passed"]:
            redis.hdel(PENDING, key)
        written.append(receipt)
    return written


def reason(task: dict[str, Any]) -> str:
    """The claim hold text for a fix waiting on its fresh session receipt."""
    return WAITS.format(check=task.get(FIELD) or "unnamed") if task.get("awaiting") == FRESH else ""
