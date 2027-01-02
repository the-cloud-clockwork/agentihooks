"""A fix is done only when a session started after its release shows it, checked by code.

A fix task names one check of scripts/feature_checks/registered. Closing it registers the fix as pending until a
receipt exists. Only the session start path writes a receipt: a freshly started session whose start is strictly later
than the moment its agentihooks or loaded bundle checkout moved to the running revision, whose revision contains the
fix's merge, runs the registered check and records what it observed. No command, agent, master or operator writes a
receipt.
"""

import contextlib
import copy
import functools
import http.client
import itertools
import json
import math
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Generator, MutableMapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.context import profile_chain
from scripts.feature_checks import register
from scripts.inbox.record_step import step
from scripts.storage.errors import NotPermitted, StoreError
from scripts.swarm import hash_pages, lab_start_check
from scripts.swarm.store import ROOT, SwarmError

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands
    from scripts.swarm.ci_only_sources import Held

PACKAGE = "the-cloud-clockwork/agentihooks"
FIELD = "fresh_check"
PENDING = f"{ROOT}:fresh-proof:pending"
RECEIPTS = f"{ROOT}:fresh-proof:receipts"
BUILDS = f"{ROOT}:fresh-proof:builds"
FRESH = "fresh"
STARTUP = "startup"
SOURCE = Path(__file__).resolve().parents[2]
PULL_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/pull/(\d+)$")
COMMIT_RE = re.compile(r"^https://github\.com/([^/]+/[^/]+)/commit/([0-9a-f]{40})$")
REMOTE_RE = re.compile(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$")
REFLOG_RE = re.compile(r"\{(\d+)\}")
SHA_RE = re.compile(r"[0-9a-f]{40}")
HISTORY = 5000
WAITS = "it waits for a session started after its release to show its fix check {check}"
NAMELESS = "closes only on a registered fresh session check"
UNBUILT = "is not in this build yet, so the task waits for the next update"
UNSURE = ", and it is not known here whether dev registers it, so the next try asks again"
NOWHERE = "is not registered on dev either, so no update brings it"
LISTING = "agentihooks ledger fresh-checks"
CLOSEST = 5
WORD_RE = re.compile(r"[a-z0-9]+")
UNANSWERED = (
    "stays open: the hosted ledger service did not say whether it knows the fresh session check {check}, "
    "try again in a minute"
)
SERVED_S, SERVED_TTL_S, SERVED_LOCKED_S = 3, 30, 120
SERVED: dict[str, tuple[float, frozenset[str] | None]] = {}
type Shown = str | Held | None


@dataclass(frozen=True)
class LandingProof:
    answer: Shown
    checks: tuple[str, ...]


Landings = dict[tuple[str, str, str], Shown | LandingProof]
LANDINGS: ContextVar[Landings | None] = ContextVar("fresh_proof_landings", default=None)
KEPT_ONLY: ContextVar[bool] = ContextVar("fresh_proof_kept_only", default=False)
GATHERED_S = 300
ON_DEV: dict[str, tuple[float, bool]] = {}
GATHERED: dict[tuple[str, tuple[str, str, str]], tuple[float, Shown | LandingProof]] = {}
Runner = Callable[..., Any]


@dataclass(frozen=True)
class Runtime:
    repo: str
    revision: str
    published_ms: int
    history: Path | None = None


def delivery_week_median() -> bool:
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


def feature_restriction() -> bool:
    from scripts.swarm import change_class

    feature = {"territory": ["scripts/tick/steps"], "claimed_by": ""}
    fix = {**feature, "change": "fix"}
    return (
        change_class.held(feature, False) and not change_class.held(fix, False) and not change_class.held(feature, True)
    )


def slave_lane_held() -> bool:
    """Whether a task held for the slave seat is not ready for a worker while a free one is, and the ledger takes a
    slave as its claimant and refuses an engineer."""
    from scripts.swarm import readiness
    from scripts.swarm_ledger import ledger_tasks

    lanes = {"held": "slave", "free": "eng"}
    rows: dict[str, Any] = {
        name: {"id": name, "title": name, "state": "open", "lane": lane} for name, lane in lanes.items()
    }
    doc: dict[str, Any] = {"overview": "o", "tasks": list(rows.values()), "phases": [], "freezes": []}
    ready: Callable[..., bool] = cast(Any, readiness).ready
    if [name for name, row in rows.items() if ready(row, rows, doc, {}, "", slug="probe")] != ["free"]:
        return False
    check: Callable[[dict[str, Any]], None] = cast(Any, ledger_tasks).check_task
    check({**rows["held"], "claimed_by": "slave@a1b2c3-0001"})
    try:
        check({**rows["held"], "claimed_by": "engineer@a1b2c3-0001"})
    except ValueError as refusal:
        return str(refusal) == ledger_tasks.SLAVE_CLAIMS
    return False


def hive_pod_identity() -> bool:
    """Whether the hub writes the pod a launch report names on the agent record, and a quiet pod is told from the
    sibling that keeps its hive beating, each only while pod identity is switched on."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import account_slots, pod_identity, presence, registry
    from scripts.hub import admission

    held = {"hive": "probe", "name": "agent", "task": {"seat": "seat"}}
    launch = dict.fromkeys(account_slots.LAUNCH_DECISION, "")
    report = {"task": "t", "generation": 0, "hive": "probe", pod_identity.FIELD: "pod-0", "launch": launch}

    def played(switch: str) -> tuple[str, bool]:
        store: Any = MagicMock()
        store.redis.get.return_value = json.dumps(held)
        store.execution_occupants.return_value = {"seat": SimpleNamespace(name="agent", execution_id="e")}
        bus: Any = open_bus(BusConfig())
        with patch.dict(os.environ, {pod_identity.SETTING: switch}):
            admission.Admission(store, MagicMock(), MagicMock()).launched("probe", report)
            for beats, pod in enumerate(("pod-0", "pod-1")):
                with patch.object(registry, "member_name", return_value=pod):
                    presence.beat(bus, "probe", beats)
            quiet = presence.pod_lost(bus, "probe", "pod-0", presence.TTL_MS)
        bus.close()
        written: dict[str, str] = store.execution_registry.set_launch.call_args.args[2]
        return written.get(pod_identity.FIELD, ""), quiet

    return (played("true"), played("false")) == (("pod-0", True), ("", False))


def _relinked(named: dict[str, str], others: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """What a task on the plan of its phase holds after a link to its own plan and after the link back."""
    from unittest.mock import MagicMock, patch

    from scripts.swarm_ledger import ledger_tasks, plan_ranges

    texts = {
        "probe:phase": "# Plan\n<!-- slice: first -->\nStep\n",
        "probe:own": "# Own\nIntro\n<!-- slice: first -->\nStep\n",
    }
    task: dict[str, Any] = {"id": "t", "lane": "eng", "phase": "p", "plan_url": "probe:phase", "plan_slice": "first"}
    task |= {"plan_lines": "2-3", "slice": "slices/phase.first"}
    ref = {"artifact": "probe:phase", "lines": "1-3"}
    doc: dict[str, Any] = {
        "plans": [{"id": name, "artifact": f"probe:{name}"} for name in ("phase", "own")],
        "phases": [{"id": "p", "plan": "plans/phase", "plan_ref": ref}],
        "slices": [{"id": "phase.first", "phase": "phases/p", "anchor": "first", "lines": "2-3"}],
        "tasks": [task, *others],
    }

    def stored(ref: dict[str, str], doc: dict[str, Any]) -> str:
        return texts[ref["artifact"]]

    context: Any = MagicMock(refused=[], meta={}, stamps={}, slug="probe", dirty=False)
    seen: list[tuple[Any, ...]] = []
    with patch.object(plan_ranges, "stored_text", side_effect=stored):
        for link in ("probe:own", "probe:phase"):
            write = {"op": "task_update", "by": "planner", "item": "tasks/t", "fields": {"plan_url": link, **named}}
            seen.append((ledger_tasks.apply(doc, write, context), task["plan_lines"], task["slice"]))
    return seen


def plan_relinked_slice() -> bool:
    """Whether a task linked to its own plan and back takes its slice's lines in each, and its slice record back."""
    return _relinked({}, []) == [(True, "3-4", ""), (True, "2-3", "slices/phase.first")]


def plan_relinked_named_slice() -> bool:
    """Whether a link back to the phase's plan that names the held slice gives its slice record, and is refused while
    another open task holds that slice."""
    named = {"plan_slice": "first"}
    holder = {"id": "o", "phase": "p", "plan_slice": "first", "plan_lines": "2-3"}
    free, held = _relinked(named, []), _relinked(named, [holder])
    away = (True, "3-4", "")
    return free == [away, (True, "2-3", "slices/phase.first")] and held == [away, (False, "3-4", "")]


def receipt_rule() -> bool:
    published = Runtime("o/r", "abc", 1000)
    return not admits(published, 1000) and admits(published, 1001)


def status_mail_open_pulls() -> bool:
    """Whether the loaded bundle's progress email keeps an open pull request in flight, keeps one whose state cannot be
    read and marks it, drops a merged one, and names no task the operator cut as a blocker."""
    from contextlib import redirect_stdout
    from io import StringIO
    from os import environ
    from unittest.mock import Mock, patch

    from scripts.swarm import fresh_checks

    collect = cast(Any, fresh_checks)._progress_email_collect()
    if collect is None:
        return False
    link = "https://github.com/probe/probe/pull/"
    states = {f"{link}1": "MERGED", f"{link}2": "OPEN", f"{link}3": ""}
    rows = [("Merged", "open", f"{link}1", False), ("Open", "open", f"{link}2", False)]
    rows += [("Unreadable", "open", f"{link}3", False), ("Cut", "blocked", "", True), ("Held", "blocked", "", False)]
    names = ("title", "state", "pr_url", "out_of_scope")
    tasks = [
        {"id": f"t-probe-{row[0]}", "phase": collect.DOC_PHASE, **dict(zip(names, row, strict=True))} for row in rows
    ]
    settings = {"enabled": False, "cadence_hours": None, "recipient": "", "branch": "dev"}

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        state = next(states[word] for word in argv if word in states)
        return subprocess.CompletedProcess(argv, 0 if state else 1, state, "")

    printed = StringIO()
    with (
        patch.multiple(
            collect,
            subprocess=Mock(run=run),
            owner_repo=Mock(return_value="probe/probe"),
            read_doc=Mock(return_value={"body": {}}),
            swarm_data=Mock(return_value={"tasks": tasks}),
            swarm_paused=Mock(return_value=False),
            doc_changes=Mock(return_value=([], 0)),
        ),
        patch.multiple(
            collect._state,
            repo_name_from_cwd=Mock(return_value="probe"),
            read_state=Mock(return_value=settings),
            read_history=Mock(return_value={}),
        ),
        patch.dict(environ, AGENTIHOOKS_SWARM="probe"),
        redirect_stdout(printed),
    ):
        collect.main([])
    report = json.loads(printed.getvalue())
    in_flight = [(row["title"], bool(row.get("unread"))) for row in report["in_flight"]]
    blockers = [row["title"] for row in report["blockers"]]
    return in_flight == [("Open", False), ("Unreadable", True)] and blockers == ["Held"]


def unloaded_repo_fix() -> bool:
    """Whether a fix landed in a repository no live hive loads needs no receipt, while one in a bundle a hive reports,
    and one judged while a hive has not reported, are registered as pending."""
    from unittest.mock import Mock, patch

    from scripts.hive import config, registry

    reports: dict[str, dict[str, list[str]]] = {"one": {"bundle": ["github.com/probe/loaded"]}, "two": {"bundle": []}}
    kept = Mock(hget=Mock(return_value=None))

    def waits(repo: str, known: dict[str, dict[str, list[str]]]) -> bool:
        def read(redis: Any, hive_id: str) -> dict[str, list[str]] | None:
            return known.get(hive_id)

        task = {"id": repo, "change": "fix", FIELD: "fresh-receipt-rule"}
        task["pr_url"] = f"https://github.com/probe/{repo}/pull/1"
        with (
            patch.object(registry, "hives", return_value=[{"id": name} for name in reports]),
            patch.object(registry, "live", return_value=True),
            patch.object(config, "read", read),
        ):
            return "waits for a session" in require(kept, "probe", task)

    asked = (waits("elsewhere", reports), waits("loaded", reports), waits("elsewhere", {"one": reports["one"]}))
    return asked == (False, True, True) and kept.hset.call_count == 2


def late_store_receipt() -> bool:
    """Whether a start the store did not answer is kept, and a later tool call hands its receipts, with that start, to
    a process of its own."""
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from unittest.mock import Mock, call, patch

    from hooks import _async, config
    from hooks.context import fresh_receipt
    from scripts.swarm import store as stores

    clock = Mock(return_value=1000.5)
    answers = [stores.Unreachable("probe"), SimpleNamespace(redis=None)]
    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(fresh_receipt, "time", SimpleNamespace(time=clock)),
        patch.object(stores, "connect", side_effect=answers) as connect,
        patch.object(_async, "fork_and_call") as fork,
        patch(f"{__name__}.record", return_value=[]) as recorded,
    ):
        try:
            fresh_receipt.run({"session_id": "probe", "source": "startup"})
        except stores.Unreachable:
            clock.return_value += fresh_receipt.GAPS_S[0]
        fresh_receipt.retry({"session_id": "probe"})
        waited = connect.call_count == 1
        later, *values = fork.call_args.args
        later(*values)
        return waited and recorded.call_args == call(None, "probe", "startup", 1_000_000)


def thread_patch_scan_offline() -> bool:
    """Whether the shared Thread patch scan asks for no newer Semgrep version, a request a CI lab unit cannot make."""
    from scripts import ci_thread_patches

    return "--disable-version-check" in ci_thread_patches.command(ci_thread_patches.RULE)


def hold_expiry_verdict() -> bool:
    """Whether a number that did not move retires a hold, a hold retired under another number is watched again from a new
    baseline, and a window with a landing and no pull request measures the red dev push runs per landing."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts.swarm import delivery_week, hold_expiry

    def measure(metric: str, since_ms: int, until_ms: int) -> float:
        return 7.0

    now = datetime.now(UTC)
    push = {"activity_type": "push", "timestamp": now.isoformat(), "before": "a", "after": "b"}

    def answer(args: list[str], repo_dir: str, run: Runner) -> str:
        if "/activity?" in args[1]:
            return json.dumps(push)
        if "/compare/" in args[1]:
            return "1"
        heads = ["b"] if "status=failure" in args[1] else []
        return json.dumps({"total": len(heads), "heads": heads})

    spec = hold_expiry.HoldSpec("probe", "median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)
    old = {"metric": "merged", "activated_ms": 0, "baseline": 3.0, "status": hold_expiry.RETIRED}
    kept: dict[str, str] = {f"{hold_expiry.KEY}:probe": json.dumps(old)}
    store = SimpleNamespace(get=kept.get, set=kept.__setitem__)
    hold_expiry.evaluate(store, 1, measure, {"probe": spec})
    watch = hold_expiry.state(store, "probe")
    until = int(now.timestamp() * 1000) + 1000
    with patch.object(delivery_week, "READS", SimpleNamespace(_gh=answer)):
        read = hold_expiry.github_measure("o/r")(hold_expiry.RED_PER_LANDING, until - hold_expiry.WINDOW_MS, until)
    return (
        hold_expiry.judged(spec, 10.0, 10.0) == hold_expiry.RETIRED
        and hold_expiry.judged(spec, 10.0, 4.0) == hold_expiry.KEPT
        and watch["status"] == hold_expiry.WATCHING
        and math.isclose(watch["baseline"], 7.0)
        and read is not None
        and math.isclose(read, 1.0)
    )


def root_slot_count() -> bool:
    from types import SimpleNamespace

    from scripts.swarm import admission_view, readiness
    from scripts.swarm.health import focus_check
    from scripts.swarm.store import SwarmConfig

    rows: list[dict[str, Any]] = [
        {"id": f"w{n}", "phase": "p1", "state": "open", "lane": "eng", "hive": readiness.ROOT} for n in range(3)
    ]
    rows[2]["phase"] = "p2"
    doc: dict[str, Any] = {"tasks": rows, "phases": [{"id": "p1"}, {"id": "p2", "out_of_scope": True}]}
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
        claims=lambda store, slug: lambda task_id: False,
        admitting=lambda store, slug, config, found: lambda task: True,
    )
    return view.waiting("probe", lambda: []) == 2 and len(reads) == 1


def hive_start_probe() -> bool:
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


def fast_to_dev(package: Path = SOURCE / "profiles" / "package") -> bool:
    """Whether the shipped branch model holds the rule Fast to dev, gate at main and the tiers rule derives from it."""
    title = "Fast to dev, gate at main"
    model = (package / "manifestos" / "CI-MANIFESTO.md").read_text(encoding="utf-8")
    tiers = (package / "rules" / "delivery-tiers.md").read_text(encoding="utf-8")
    return f"\n**{title}**" in model.partition("\n## 3. ")[2].partition("\n## ")[0] and title in tiers


def branch_lanes_checkout() -> bool:
    from scripts import ci_checkout_imports

    return not ci_checkout_imports.absent(SOURCE)


def changed_tests_one_fetch() -> bool:
    """Whether the list of changed tests, made in a clone that left old contents behind, is right and took one fetch."""
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from scripts.ci_mutation import scope

    plain = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
    options = [part for setting in plain for part in ("-c", setting)]
    names = [f"tests/test_{number}.py" for number in range(3)]
    with TemporaryDirectory() as folder:
        source, clone, trace = (Path(folder) / name for name in ("source", "clone", "trace"))
        (source / "tests").mkdir(parents=True)

        def git(*words: str) -> None:
            subprocess.run(["git", *options, "-C", str(source), *words], check=True, capture_output=True, timeout=30)

        git("init", "-q", "-b", "dev")
        git("config", "uploadpack.allowFilter", "true")
        git("config", "uploadpack.allowAnySHA1InWant", "true")
        for value in range(2):
            for name in names:
                (source / name).write_text(f"def test_it():\n    assert {value}, {name!r}\n")
            git("add", ".")
            git("commit", "-q", "-m", "probe")
        git("clone", "-q", "--filter=blob:none", source.as_uri(), str(clone))
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
            found = scope.branch_tests(clone, "HEAD~1", "HEAD")
        events = [json.loads(line) for line in trace.read_text().splitlines()]
    fetches = [event for event in events if event["event"] == "child_start" and "fetch" in event["argv"]]
    return found == tuple(f"{name}::test_it" for name in names) and len(fetches) == 1


def load_shard_median_ratio() -> bool:
    from scripts import ci_load_ratio

    noisy = ([1.000, 0.994, 0.907, 0.999, 1.264], [1.113, 0.982, 0.995, 1.013, 1.005])
    return (
        all(not ci_load_ratio.grade(ratios, 1.1) for ratios in noisy)
        and bool(ci_load_ratio.grade([1.15] * 5, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4, 1.1))
        and bool(ci_load_ratio.grade([1.0] * 4 + [None], 1.1))
    )


def ledger_life_leftovers() -> bool:
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from hooks.context import keep_going
    from scripts.swarm_ledger import storage

    hook: Any = keep_going
    boundary = json.dumps({"type": "system", "subtype": hook.BOUNDARY})
    with TemporaryDirectory() as folder:
        rows = storage.ledger_life_probe(Path(folder))
        transcript = Path(folder) / "session.jsonl"
        transcript.write_text(f"unreadable {hook.BOUNDARY}\n{boundary}\n")
        with patch.object(hook.common, "log") as logged:
            closes = hook._own_boundary(transcript, 0)
        return [row["created_at"] for row in rows] == [None] and closes and logged.called


def slave_reply_route() -> bool:
    from types import SimpleNamespace
    from unittest.mock import patch

    from scripts.inbox.seats import Occupancy, SeatRegistry
    from scripts.swarm.store import RedisStore
    from scripts.swarm_v2 import slave_seats, stand_in

    name = "slave@abcdef-0001"

    def routed(state: str) -> str:
        agents = [SimpleNamespace(name=name, state=state)]
        with (
            patch.object(SeatRegistry, "known_seat", return_value="slave@probe-swarm"),
            patch.object(SeatRegistry, "occupant", return_value=Occupancy(name, 1)),
            patch.object(RedisStore, "agents", return_value=agents),
            patch.object(stand_in, "current", return_value=stand_in.StandIn()),
        ):
            return slave_seats.reroute_item(object(), "engineer@abcdef-0002", name)

    return (routed("working"), routed("ended")) == (name, "master@probe-swarm")


def memory_packs_by_owner() -> bool:
    """Whether a context pack and a lesson made from sessions of two owners open with the right to both, and answer a
    reader of one owner as if they did not exist."""
    from tempfile import TemporaryDirectory

    from hooks.memory import revocation
    from hooks.memory.api.ingest import Grant, stored_identity
    from hooks.memory.catalog import Catalog, SessionSource

    def read(projects: list[str], key: str) -> list[str]:
        answers: list[str] = []
        for reader in (stored.pack, stored.lesson):
            try:
                answers.append(str(reader(Grant("probe", "probe", frozenset(projects)), "probe", key)["text"]))
            except revocation.Withheld as error:
                answers.append(f"withheld: {error}")
        return answers

    owners = ["probe/a", "probe/b"]
    sessions = [stored_identity(owner, "session") for owner in owners]
    with TemporaryDirectory() as folder:
        catalog: Any = Catalog(Path(folder) / "catalog.sqlite3")
        for uid in sessions:
            catalog.register(SessionSource("probe", uid, "g", "claude", uid, "retain-until-deleted"))
        stored: Any = cast(Any, revocation).Propagator(catalog)
        stored.put_pack("probe", "held", {"text": "held"}, sessions)
        stored.put_lesson("probe", "held", "held", sessions)
        opened, missing = read(owners, "held"), read(owners, "missing")
        narrow = [read([owner], "held") for owner in owners]
        catalog.close()
    return opened == ["held", "held"] and narrow == [missing, missing]


def hive_request_names_pod() -> bool:
    """Whether a hive names its pod in its refresh and join requests while pod identity is on, and in neither while it
    is off."""
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from scripts.hive import auth, cli, join, registry

    grant = {"id": "probe"}

    def posted(switch: str) -> list[Any]:
        with TemporaryDirectory() as folder, patch.object(cli, "_post", return_value=grant) as post:
            environ = {
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_HIVE_URL": "https://probe",
                "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "probe",
                "AGENTIHOOKS_HIVE_POD_IDENTITY": switch,
            }
            cli.refresh_env(environ)
            join.enroll(Path(folder) / auth.ENV_FILE, environ)
        return [made.args[2] for made in post.call_args_list]

    plain = {"ledger_credential": "probe"}
    return posted("") == [plain] * 2 and posted("true") == [{**plain, "member": registry.member_name()}] * 2


def slave_placement_refusal() -> bool:
    from unittest.mock import Mock, patch

    from scripts.swarm.store import AgentRecord, SwarmConfig
    from scripts.swarm_v2 import slave_seats

    values: dict[str, str] = {}

    def keep(key: str, seat: str, value: str) -> None:
        values[seat] = value

    master = AgentRecord("probe-master", "master", "master", harness="claude", model="model", effort="high")
    replies: dict[str, Any] = {
        "agents.return_value": [master],
        "key.return_value": "slave-respawn",
        "redis.hgetall.return_value": values,
        "redis.hset.side_effect": keep,
    }
    store = cast(Any, Mock(**replies))
    refusal = "no live hive takes slave"
    room = "no hive for slave has room: full"

    def answering(text: str) -> Mock:
        return Mock(placement_refusal=Mock(return_value=text))

    config = SwarmConfig("probe", "/repo", 1, 1)
    payload = {"master": master.name}
    with patch.object(slave_seats.masters, "held", return_value={"master@probe": master.name}):
        refused = slave_seats.launch("probe", config, store, answering(refusal), "slave", payload, 1)
        before = dict(values)
        waited = slave_seats.launch("probe", config, store, answering(room), "slave", payload, 2)
    record = slave_seats.respawn_records(store, "probe").get("slave@probe", {})
    return (
        refused == refusal
        and waited == room
        and record.get("failures") == 1
        and record.get("since_ms") == 1
        and record.get("next_ms") == 60_001
        and record.get("error") == refusal
        and values == before
    )


def fable_swarm_launch() -> bool:
    from contextlib import redirect_stderr
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest.mock import Mock, patch

    from scripts import claude_quota_balancer as quota
    from scripts.swarm import default_models, store

    raw = {"slug": "probe", "repo": "/repo", "max_eng": "1", "max_ci": "1", "state": "open", "claude_model": "sonnet"}
    replies: dict[str, Any] = {"hgetall.return_value": raw}
    client = Mock(**replies)
    empty: dict[str, Any] = {"hgetall.return_value": {}}
    general = Mock(**empty)
    fallback = default_models.DEFAULTS["claude"]
    with TemporaryDirectory() as home:
        environment = {"CLAUDE_CONFIG_DIR": home, "AGENTIHOOKS_SWARM": "probe"}
        args = ["--model=fable", "--resume"]

        def observes(expected: str) -> bool:
            output = StringIO()
            with redirect_stderr(output):
                launched = quota.model_launch_args(args, "__fresh_fable_probe__", environment)
            lines = output.getvalue().splitlines()
            return (
                launched == ["--resume", "--model", expected]
                and len(lines) == 1
                and "Fable" in lines[0]
                and f"launching {expected}" in lines[0]
            )

        with (
            patch.object(store, "shared_client", return_value=general),
            patch.object(store, "redis_client", return_value=client) as reader,
            patch.object(quota, "cached_observations", return_value=[]),
        ):
            if not observes("sonnet"):
                return False
            client.configure_mock(**{"hgetall.return_value": {}})
            if not observes(fallback):
                return False
            reader.configure_mock(side_effect=RuntimeError("store unavailable"))
            if not observes(fallback):
                return False
            with patch.object(quota, "model_eligibility", return_value=(True, "")):
                output = StringIO()
                with redirect_stderr(output):
                    launched = quota.model_launch_args(args, "__fresh_fable_probe__", environment)
                return launched == args and not output.getvalue()


def seat_launch_lines_kept() -> bool:
    """Whether the result line of a seat launch stays stored when the step that read it fails and until the pass takes
    the return of the step that reports it, and is reported no more after that."""
    from contextlib import suppress
    from types import SimpleNamespace

    from scripts.swarm import launch_lines
    from scripts.tick.step import Write

    told = ["probe launch failed"]
    rows = [json.dumps(told)]
    removals: list[Write] = []

    def key(*parts: str) -> str:
        return ":".join(parts)

    def lrange(name: str, start: int, end: int) -> list[str]:
        return list(rows)

    def ltrim(name: str, start: int, end: int) -> None:
        del rows[:start]

    def failing() -> list[str]:
        raise TimeoutError

    store = SimpleNamespace(key=key, redis=SimpleNamespace(lrange=lrange, ltrim=ltrim))
    token = launch_lines.REMOVALS.set(removals)
    try:
        with suppress(TimeoutError):
            launch_lines.reporting(store, "probe", "slave", failing)
        reported = launch_lines.reporting(store, "probe", "slave", list)
        kept = len(rows)
        for removal in removals:
            launch_lines.remove(store, removal)
        return (reported, kept, launch_lines.reporting(store, "probe", "slave", list)) == (told, 1, [])
    finally:
        launch_lines.REMOVALS.reset(token)


def agent_member_unwritten() -> bool:
    """Whether an updated agent record without a pod name is stored with no member key, which an older reader refuses,
    and one with a name keeps it."""
    from dataclasses import replace
    from unittest.mock import Mock, patch

    from scripts.swarm import lease
    from scripts.swarm.execution import ExecutionRegistry
    from scripts.swarm.store import AgentRecord

    def stored(member: str) -> dict[str, Any]:
        agent = AgentRecord(
            "probe", "eng", "probe", seat="eng-1@probe", execution_id="probe", generation=1, member=member
        )
        doc: dict[str, Any] = {"executions": {"probe": agent.row()}, "archive": {}, "intents": {}}

        def fenced(_store: object, _slug: str, _epoch: object, change: Callable[[dict[str, Any]], Any]) -> Any:
            return change(doc)

        with patch.object(lease, "fenced", fenced):
            ExecutionRegistry(Mock()).update("probe", replace(agent, pane_id="w1:p1"))
        return cast(dict[str, Any], doc["executions"]["probe"])

    bare, named = stored(""), stored("probe-0")
    return "member" not in bare and bare["pane_id"] == "w1:p1" and AgentRecord(**named).member == "probe-0"


def doctor_dev_workflow_no_checkout() -> bool:
    """Whether the Doctor finds a red dev workflow by the repository name in the settings of a swarm whose checkout
    folder is missing, and reports a failed read as a failed detector."""
    from functools import partial
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.doctor import ci, ci_read, detect
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig("probe", "/gone", 1, 0, repo_origin="github.com/o/r")
    store = SimpleNamespace(redis=Mock(), config=Mock(return_value=config))
    red = {"name": "probe", "path": ".github/workflows/probe.yml", "conclusion": "failure"}
    runs = [red | {"id": number, "created_at": "", "html_url": ""} for number in range(ci.DEV_STREAK)]

    def answers(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "cwd" in options or options["env"]["GH_REPO"] != "o/r":
            raise FileNotFoundError(options.get("cwd"))
        rows = runs if command[2] == ci_read.DEV_PUSHES else []
        return subprocess.CompletedProcess(command, 0, "\n".join(map(json.dumps, rows)), "")

    def read(run: Runner) -> tuple[list[str], list[str]]:
        with patch.object(ci_read, "dev_pushes", partial(cast(Any, ci_read).dev_pushes, run=run)):
            reader = detect.readers(store, None, "probe", 1, environ={})["dev workflow"]
            found, failed = cast(Any, detect).collect({"dev workflow": reader})
        return [finding.id for finding in found], [line.split(": ")[1] for line in failed]

    down = Mock(side_effect=subprocess.CalledProcessError(1, "gh"))
    return read(answers) == (["red-dev-workflow/probe.yml"], []) and read(down) == ([], ["CalledProcessError"])


class _LabRecords:
    """The records of the lab's bucket in a dict, counting the ones a read is sent."""

    def __init__(self) -> None:
        from types import SimpleNamespace

        self.bus = SimpleNamespace(_nc=SimpleNamespace(stats={"reconnects": 0}, is_connected=True))
        self.logins, self.sent, self._revision, self._held = self, 0, 0, dict[str, Any]()
        self._notes: dict[str, dict[str, str]] = {}

    def put(self, key: str, value: bytes | None) -> None:
        from scripts.inbox.records import Record

        self._revision += 1
        self._held[key] = Record(value, self._revision)

    def get(self, key: str) -> Any:
        return self.many([key])[key]

    def many(self, keys: list[str]) -> dict[str, Any]:
        from scripts.inbox.records import Record

        self.sent += len(keys)
        return {key: self._held.get(key, Record(None, 0)) for key in keys}

    def at_once(self, keys: list[str]) -> tuple[dict[str, Any], bool]:
        return self.many(keys), True

    def below(self, root: str, beside: str = "", revision: int = 0) -> dict[str, Any]:
        return self.since(root, 0, revision)

    def since(self, root: str, after: int, revision: int) -> dict[str, Any]:
        return self.many(
            [key for key, one in self._held.items() if key.startswith(f"{root}.") and one.revision > after]
        )

    def notes(self, root: str) -> dict[str, dict[str, str]]:
        found = {
            key: self._notes.get(key, {})
            for key, record in self._held.items()
            if key.startswith(f"{root}.") and record.value is not None
        }
        self.sent += len(found)
        return found

    def now_ms(self) -> int:
        return 1_800_000_000_000

    def verify(self, step: Any, keys: list[str]) -> None:
        self.sent += len(keys)

    def commit(self, step: Any) -> None:
        for key, write in {**step.fresh, **step.unchecked, **step.writes}.items():
            self.put(key, write.value)
            self._notes[key] = dict(write.notes)


def _lab_client(records: _LabRecords) -> Any:
    """Return a store client over the lab's records in memory."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient

    records.put(GATE, ON_RECORDS.encode())
    return StoreClient(lambda: cast(Any, records))


def memory_client() -> Any:
    return _lab_client(_LabRecords())


def lab_queue_reads_changes() -> bool:
    """Whether an ask of a lab worker after one claim is sent a few records and names the same jobs in order without the
    claimed one, and the whole queue is read again once the connection was lost."""
    from scripts.ci_lab.queue import Queue
    from scripts.ci_lab.units import Unit
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient

    records, waiting = _LabRecords(), 450
    records.put(GATE, ON_RECORDS.encode())
    jobs = Queue(StoreClient(lambda: cast(Any, records)))

    def walk() -> tuple[list[str], int]:
        before = records.sent
        found = [name for name, read in jobs.waiting() if read() is not None]
        return found, records.sent - before

    names = jobs.enqueue([Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(waiting)], "head", {})
    first, _ = walk()
    job = jobs.job(names[0])
    claimed = job is not None and jobs.claim(job, "worker", "token", 100, 50)
    after, changed = walk()
    records.bus._nc.stats["reconnects"] += 1
    again, whole = walk()
    return claimed and first == names and after == again == names[1:] and changed < 10 and whole > waiting


def lab_keep_reads_changes() -> bool:
    """Whether the lab scheduler stores a changed grade of many units from the copy its pass read, sent a few records,
    and another scheduler reads that grade whole."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.grade_state import Slot, State

    records, units = _LabRecords(), {f"test:{number}": Slot("test", str(number), []) for number in range(450)}
    lab: Any = scheduler.Scheduler
    engine, other = (lab(_lab_client(records), None, None, None) for _ in range(2))
    state = State("run", "o/r", "a" * 40, "b" * 40, 0, "lane", "", "", scheduler.Flags(), {}, [], units=units)
    engine.save(state)
    engine.grade("run")
    before = records.sent
    state.hold = 7
    engine._keep(state)
    return records.sent - before < 40 and other.grade("run") == state


def lab_load_reads_changes() -> bool:
    """Whether a second load build of the lab scheduler with nothing changed gives the same figures from a few records,
    one after a claim counts that unit as running, and one after a lost connection reads every waiting unit again."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.units import Priority, Unit

    records, waiting = _LabRecords(), 450
    client = _lab_client(records)
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    units = [Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(waiting)]
    names = engine.queue.enqueue(units, "head", {})
    grade = {"revision": 1, "tier": int(Priority.PROMOTION), "hits": 0, "jobs": names}
    client.hset(scheduler.RECORDS, "grade", json.dumps(grade))
    client.hset(scheduler.REVISIONS, "grade", 1)
    client.sadd(scheduler.LIVE, "grade")

    def built() -> tuple[Any, int]:
        before = records.sent
        load = engine.load(1000)
        return load, records.sent - before

    first, _ = built()
    again, quiet = built()
    job = engine.queue.job(names[0])
    claimed = job is not None and engine.queue.claim(job, "worker", "token", 100, 50)
    after, changed = built()
    records.bus._nc.stats["reconnects"] += 1
    whole, sent = built()
    counted = first == again and dict(first.pending_slots) == {"promotion": waiting}
    moved = claimed and after == whole and dict(after.pending_slots) == {"promotion": waiting - 1}
    return counted and moved and dict(after.running) == {"promotion": 1} and max(quiet, changed) < 40 and sent > waiting


CHECKS: MutableMapping[str, Callable[[], bool]] = register.Register()


def admits(runtime: Runtime, started_ms: int) -> bool:
    """Whether a session that started at the moment may prove fixes in the runtime: strictly after it went live."""
    return started_ms > runtime.published_ms


def field_key(slug: str, task_id: str) -> str:
    return f"{slug}/{task_id}"


def _git(source: Path, args: list[str], run: Runner) -> str:
    done = run(["git", "-C", str(source), *args], capture_output=True, text=True, timeout=20)
    return done.stdout.strip() if done.returncode == 0 else ""


def _installed(source: Path) -> Runtime | None:
    """The runtime of the package a hive image installed, by the full commit its build wrote: live since the pod
    started, with its history in this hive's own clone."""
    named = [path.read_text().strip() for path in source.glob("agentihooks-*.dist-info/commit")]
    if len(named) != 1 or not SHA_RE.fullmatch(named[0]):
        return None
    from scripts.hive import daemon
    from scripts.swarm_v2.runtime import process

    started = process.started_ms()
    clone = Path(daemon.local_checkout(f"github.com/{PACKAGE}"))
    return Runtime(PACKAGE, named[0], started, clone) if started else None


def runtime(source: Path = SOURCE, run: Runner = subprocess.run) -> Runtime | None:
    """The repository, revision and go live moment of the agentihooks source this process runs from."""
    revision = _git(source, ["rev-parse", "HEAD"], run)
    if not revision:
        return _installed(source)
    moved = REFLOG_RE.search(_git(source, ["reflog", "-1", "--date=unix", "--format=%gd", "HEAD"], run))
    remote = REMOTE_RE.search(_git(source, ["remote", "get-url", "origin"], run))
    if not (moved and remote):
        return None
    return Runtime(remote.group(1).lower(), revision, int(moved.group(1)) * 1000)


@functools.cache
def revision() -> str:
    """The commit this process runs from, empty when it cannot say."""
    found = runtime()
    return found.revision if found else ""


def build() -> str:
    """The build that judges whether a named check is registered: the commit of this process and the checks it or the
    hosted ledger service knows. Empty when that service did not answer."""
    names = served()
    if names is None:
        return ""
    return sha256(json.dumps([revision(), sorted({*CHECKS, *names})]).encode()).hexdigest()


def contains(source: Path, found: Runtime, pr_url: str, run: Runner = subprocess.run) -> bool:
    """Whether the runtime revision holds the fix: the landed commit its url names, not reverted since, or a pull
    request's squash merge into dev, with more commits whose subject ends with its number than reverts of them."""
    source = found.history or source
    if commit := COMMIT_RE.match(pr_url or ""):
        if commit.group(1).lower() != found.repo:
            return False
        sha = commit.group(2)
        reverted = ["log", "-1", "--fixed-strings", f"--grep=This reverts commit {sha}", "--format=%H", found.revision]
        held = _git(source, ["merge-base", sha, found.revision], run) == sha
        return held and not _git(source, reverted, run)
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


def marked(task: dict[str, Any]) -> bool:
    """Whether the task itself says it needs a receipt: a fix, a task naming a check or one already waiting for it."""
    from scripts.swarm import change_class

    return change_class.classify(task) == change_class.FIX or bool(task.get(FIELD)) or task.get("awaiting") == FRESH


def _loaded(repo: str) -> bool:
    """Whether sessions load the repository: agentihooks itself or a bundle of this machine."""
    if repo == PACKAGE:
        return True
    roots = profile_chain.bundle_roots(cast(Any, profile_chain).read_state())
    return any(found.repo == repo for _, root in roots if (found := runtime(root)) is not None)


def _unloaded(redis: Any, url: str) -> bool:
    """Whether a landing link names a repository no session loads: not this machine, which may be a service without a
    bundle, and none of the live hives, each of which must have reported its bundle."""
    from scripts.hive import config, registry

    link = COMMIT_RE.match(url) or PULL_RE.match(url)
    if link is None or _loaded(repo := link.group(1).lower()):
        return False
    at = registry.wall_ms()
    read: Callable[[Any, str], dict[str, Any] | None] = cast(Any, config).read
    reports = [read(redis, hive["id"]) for hive in registry.hives(redis) if registry.live(hive, at)]
    reported: list[list[str] | None] = [report.get("bundle") if report else None for report in reports]
    return bool(reported) and all(found is not None and f"github.com/{repo}" not in found for found in reported)


class Unasked(Exception):
    """Only GitHub can answer, and ``kept_only`` holds the question back. It is no SwarmError, which the judges take
    for a failed read."""


@contextlib.contextmanager
def kept_only(held: bool = True) -> Generator[None]:
    """Judge landings inside from kept answers alone when ``held``: a question to GitHub raises Unasked."""
    token = KEPT_ONLY.set(held)
    try:
        yield
    finally:
        KEPT_ONLY.reset(token)


def _asks() -> None:
    if KEPT_ONLY.get():
        raise Unasked


def _read(path: str) -> Any:
    from scripts.swarm import github_reads, merge_queue

    _asks()
    with github_reads.calling("swarm.fresh_proof"):
        return merge_queue.rest(path, subprocess.run)


def unmarked(task: dict[str, Any]) -> str:
    """Why a task nobody marked may not close: its landing, the link in pr_url, changed what an agent or the operator
    sees and no check is named, or no green job ran the scripts it changed that only workflows start. Empty when it is
    marked, landed nothing, landed where no session loads it or only such scripts and a green job ran them."""
    from scripts.swarm import done_gate, tests_only_proof

    url = task.get("pr_url") or ""
    commit = COMMIT_RE.match(url)
    link = commit or PULL_RE.match(url)
    if marked(task) or link is None or not _loaded(link.group(1).lower()):
        return ""
    repo, ref = link.groups()
    path, why = "", ""
    try:
        files = done_gate.visible_files(task, repo, ref, tests_only_proof.lasting(task, _read))
        path = next(files, "")
        if path and commit:
            shown = tests_only_proof.scripts_shown(task, repo, ref, itertools.chain([path], files), _read)
            if isinstance(shown, str):
                return shown
            path, why = shown.path, f" ({shown.why})"
    except tests_only_proof.UNREADABLE as exc:
        raise SwarmError(f"could not read what {url} changed on GitHub, try again when it answers: {exc}") from exc
    if not path:
        return ""
    return (
        f"tasks/{task['id']} is not marked as a fix, but its landing changed {path}, which an agent or the operator "
        f"sees{why}, so it {NAMELESS}: send the front door master {url} to {_naming_hint(task)}"
    )


def _naming_hint(task: dict[str, Any]) -> str:
    """How to name a check for the task: the command that lists them all and the few whose names share most words with
    its id and title."""
    words = {word for word in WORD_RE.findall(f"{task['id']} {task.get('title') or ''}".lower()) if len(word) > 3}
    shared = {name: len(words.intersection(name.split("-"))) for name in CHECKS}
    close = sorted((name for name, count in shared.items() if count), key=lambda name: (-shared[name], name))
    near = f", such as {', '.join(close[:CLOSEST])}" if close else ""
    return f"set {FIELD}= to a name that {LISTING} lists{near}"


def unmarked_landing(task: dict[str, Any], *links: str) -> str:
    """As ``unmarked``, for the first of the task's landing links that refuses."""
    return next(filter(None, (unmarked({**task, "pr_url": link}) for link in links if link)), "")


def registered_by(task: dict[str, Any]) -> list[str]:
    """The names of the checks the task's landing, the link in pr_url, registered. Raises when GitHub cannot say. The
    answer for a commit is asked once."""
    from scripts.swarm import done_gate, tests_only_proof
    from scripts.swarm.dev_push_watch import TASK

    url = task.get("pr_url") or ""
    commit = COMMIT_RE.match(url)
    link = commit or PULL_RE.match(url)
    if link is None:
        return []
    repo, ref = link.groups()

    def ask() -> list[str]:
        return done_gate.registered_checks(task, repo, ref, tests_only_proof.lasting(task, _read))

    numbered = done_gate.numbered_in(task, f"https://github.com/{repo}")
    asked = (repo, ref, task["id"], task.get("issue_url") or "", numbered, TASK.pattern)
    try:
        return tests_only_proof.remembered("registered", asked, ask) if commit else ask()
    except (KeyError, TypeError) as exc:
        raise SwarmError(f"could not read what {url} changed on GitHub: {exc}") from exc


def _landed(url: str) -> str | None:
    """The message of a landed commit. One found on dev is kept, since dev only grows."""
    from scripts.swarm import ledger_events, tests_only_proof

    def ask() -> str | None:
        _asks()
        return ledger_events.landed(url)

    return tests_only_proof.remembered("message", (url,), ask)


def landed_checks(task: dict[str, Any]) -> tuple[str, ...]:
    from scripts.swarm import done_gate

    url = task.get("pr_url") or ""
    if not task.get(FIELD) or not COMMIT_RE.match(url):
        return ()
    try:
        checks = tuple(registered_by(task))
    except SwarmError:
        return ()
    if task[FIELD] not in checks or done_gate.off_dev(task, url, _landed):
        return ()
    return checks


def require_landed(redis: Any, slug: str, task: dict[str, Any]) -> str:
    """As ``require``, and also why an unmarked task may not close, judged by what it landed."""
    return unmarked(task) or require(redis, slug, task)


def _listed(url: str) -> frozenset[str] | None:
    from scripts.swarm_ledger import ledger_link

    try:
        with cast(Any, ledger_link).urlopen(urllib.request.Request(f"{url}/api/v1/fresh-checks"), SERVED_S) as response:
            names: Any = json.loads(response.read())["data"]
            return frozenset(cast(list[str], names)) if isinstance(names, list) else None
    except urllib.error.HTTPError as exc:
        return frozenset() if exc.code == 404 else None
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, SystemExit):
        return None


def served(kept_s: float = SERVED_TTL_S) -> frozenset[str] | None:
    """The check names the hosted ledger service lists, whose package may be newer than this host's: none without a
    service or from one too old to list them, None when it did not answer. An answer younger than kept_s is reused."""
    from scripts.swarm_ledger import hosted_probe

    url: str = (
        os.environ.get("LEDGER_URL", "").strip().rstrip("/")
        or cast(Any, hosted_probe).address()
        or os.environ.get("SWARM_URL", "").strip().rstrip("/")
    )
    if not url:
        return frozenset()
    kept = SERVED.get(url)
    if kept is None or time.monotonic() - kept[0] >= kept_s:
        names = _listed(url)
        kept = SERVED[url] = (time.monotonic(), names)
    return kept[1]


def kept_on_dev(check: str) -> bool | None:
    """Whether dev registers the check by what ``on_dev`` was told within GATHERED_S, asking nobody: None when it was
    told nothing, False for a text no check can be named."""
    if "_" in check or not check.replace("-", "_").isidentifier():
        return False
    kept = ON_DEV.get(check)
    return kept[1] if kept and time.monotonic() - kept[0] < GATHERED_S else None


def on_dev(check: str) -> bool | None:
    """Whether dev registers the check, None when GitHub did not say."""
    from scripts.swarm import done_gate

    if (kept := kept_on_dev(check)) is not None:
        return kept
    try:
        answer = _read(f"repos/{PACKAGE}/contents/{done_gate.REGISTERED}/{check.replace('-', '_')}.py?ref=dev")
    except SwarmError as exc:
        if "HTTP 404" not in str(exc):
            return None
        found = False
    else:
        if answer.get("type") != "file":
            return None
        found = True
    ON_DEV[check] = (time.monotonic(), found)
    return found


def _ask_dev(task: dict[str, Any], names: Collection[str] | None) -> None:
    """Ask dev about a named check none of names is, for the write that judges the task under the ledger lock."""
    check = task.get(FIELD) or ""
    if check and (names is None or check not in names):
        on_dev(check)


def _unlisted(task: dict[str, Any], held: str, known: Callable[[str], bool | None]) -> str:
    """The refusal of a fix whose check is missing or not listed: one dev lacks too is wrong, any other named one
    waits for the next update."""
    check = task.get(FIELD) or ""
    if not check:
        return f"a fix {NAMELESS}{held}: {_naming_hint(task)}"
    registered = known(check)
    if registered is False:
        return f"a fix {NAMELESS}{held}: {check} {NOWHERE}; {_naming_hint({'id': check})}"
    return f"a fix {NAMELESS}{held}: {check} {UNBUILT}{UNSURE if registered is None else ''}"


class Unregistered(SwarmError):
    """The waits text of a fix whose check this login may not register; the controller's merge pass registers it."""


def _known(task: dict[str, Any], kept_s: float) -> Collection[str] | None:
    check = task.get(FIELD) or ""
    names = CHECKS if check in CHECKS else served(kept_s) if check else frozenset[str]()
    if not check or names is not None and check in names:
        return names
    if (gathered := LANDINGS.get()) is not None:
        found = gathered.get(_landing_key(task))
        checks = found.checks if isinstance(found, LandingProof) else ()
    else:
        checks = landed_checks(task)
    return frozenset((*(names or ()), *checks)) if checks else names


def _receipted(
    redis: Any,
    slug: str,
    task: dict[str, Any],
    names: Collection[str] | None,
    known: Callable[[str], bool | None],
) -> bool:
    """Whether the task's receipt passed for a check that is one of names or that dev registers, as known says."""
    check = task.get(FIELD) or ""
    if not check or not passed(redis, slug, task):
        return False
    return names is not None and check in names or known(check) is True


def _landing_key(task: dict[str, Any]) -> tuple[str, str, str]:
    """The fields of a task that decide what GitHub says of its landing."""
    return task["id"], task.get("pr_url") or "", task.get("issue_url") or ""


def _github_landing(task: dict[str, Any]) -> Shown:
    from scripts.swarm import tests_only_proof

    return tests_only_proof.require(task, _read)


def ask_landings(slug: str, tasks: list[dict[str, Any]]) -> Landings:
    """What GitHub says of the landing of each fix a write closes, asked before that write takes the ledger lock, or
    as ``gather_landings`` kept it; a fix without a landed commit, with a passed receipt or landed where no session
    loads it is asked about by nobody."""
    from scripts.swarm import store

    found: Landings = {}
    fixes = [task for task in tasks if marked(task)]
    landed = [task for task in fixes if COMMIT_RE.match(task.get("pr_url") or "")]
    for task in fixes:
        if task not in landed:
            _ask_dev(task, _known(task, SERVED_TTL_S))
    if not landed:
        return found
    with contextlib.suppress(SwarmError, StoreError):
        redis = store.connect().redis
        for task in landed:
            names = _known(task, SERVED_TTL_S)
            if _unloaded(redis, task["pr_url"]):
                continue
            _ask_dev(task, names)
            if not _receipted(redis, slug, task, names, kept_on_dev):
                key = _landing_key(task)
                kept = _gathered(slug, key)
                answer = kept[1] if kept else _github_landing(task)
                check = task.get(FIELD) or ""
                if not isinstance(answer, LandingProof) and check not in CHECKS and names and check in names:
                    answer = LandingProof(answer, (check,))
                found[key] = answer
    return found


def _gathered(slug: str, key: tuple[str, str, str]) -> tuple[float, Shown | LandingProof] | None:
    """The time and the answer gather_landings kept for this landing, None once it is older than GATHERED_S."""
    kept = GATHERED.get((slug, key))
    return kept if kept and time.monotonic() - kept[0] < GATHERED_S else None


def gather_landings(slug: str, tasks: list[dict[str, Any]]) -> None:
    """Ask GitHub about these landings and keep the answers for the write that closes the tasks next. Only a proven
    landing is not asked about again, so a refused close is judged afresh by its next try."""
    keys = {_landing_key(task) for task in tasks}
    for (ledger, key), (_, answer) in list(GATHERED.items()):
        if _gathered(ledger, key) is None or (ledger == slug and key in keys and answer != ""):
            GATHERED.pop((ledger, key), None)
    for key, answer in ask_landings(slug, tasks).items():
        GATHERED[slug, key] = (time.monotonic(), answer)


@contextlib.contextmanager
def landings_kept(found: Landings) -> Generator[None]:
    """Give the write inside, and no other, the answers asked for it."""
    token = LANDINGS.set(found)
    try:
        yield
    finally:
        LANDINGS.reset(token)


def kept_landing(task: dict[str, Any]) -> Shown:
    found = (LANDINGS.get() or {}).get(_landing_key(task))
    return found.answer if isinstance(found, LandingProof) else found


def require(
    redis: Any,
    slug: str,
    task: dict[str, Any],
    kept_s: float = SERVED_TTL_S,
    landing: Callable[[dict[str, Any]], Shown] = _github_landing,
) -> str:
    """Why a marked task may not close yet, registering it as pending; empty when unmarked, landed where no session
    loads it or its receipt passed. An answer of the hosted ledger service younger than kept_s is reused, and landing
    says whether tests alone landed and ran. Raises Unregistered when the login may not write the pending list.
    """
    if not marked(task) or _unloaded(redis, task.get("pr_url") or ""):
        return ""
    check = task.get(FIELD) or ""
    names = _known(task, kept_s)
    known = kept_on_dev if landing is kept_landing else on_dev
    if _receipted(redis, slug, task, names, known):
        return ""
    shown = landing(task)
    if isinstance(shown, str):
        return shown
    if names is None:
        return f"tasks/{task['id']} {UNANSWERED.format(check=check)}"
    if check not in names:
        held = f" for {shown.path} ({shown.why})" if shown else ""
        return _unlisted(task, held, known)
    entry = {"slug": slug, "task": task["id"], "check": check, "pr_url": task.get("pr_url", "")}
    waits = f"tasks/{task['id']} {WAITS.format(check=check)}"
    try:
        redis.hset(PENDING, field_key(slug, task["id"]), json.dumps(entry))
    except NotPermitted as exc:
        raise Unregistered(waits) from exc
    return waits


def _observe(check: str) -> bool:
    try:
        return CHECKS[check]() is True
    except lab_start_check.CannotTell:
        raise
    except Exception:
        return False


def _answer(check: str) -> dict[str, Any]:
    """Return what a receipt records of a check: whether it passed, and why when this machine cannot tell."""
    try:
        return {"passed": _observe(check)}
    except lab_start_check.CannotTell as reason:
        return {"passed": False, "cannot_tell": str(reason)}


def _unless_proven(redis: Any, name: str, key: str, entry: dict[str, Any], value: dict[str, Any]) -> bool:
    """Whether value was written to the hash name, which it is unless the kept receipt passed for the landing and check
    of the pending entry. The compare and the write are one step, so a pass written meanwhile is seen."""

    def body(commands: "Commands") -> bool:
        kept = _load(commands.hget(RECEIPTS, key))
        if kept.get("passed") and all(kept.get(part) == entry.get(part) for part in ("pr_url", "check")):
            return False
        commands.hset(name, key, json.dumps(value))
        return True

    return step(redis, body, (RECEIPTS, name))


def _note_builds(redis: Any, held: dict[str, dict[str, Any]], pending: dict[str, str]) -> None:
    """Keep, once per landing, the first running build a session start saw holding a pending fix, and none for a fix
    proven meanwhile. A login that may not write it proves no fix either, so its build is left out."""
    noted = hash_pages.picked(redis, BUILDS, held)
    with contextlib.suppress(NotPermitted):
        for key, build in held.items():
            if _load(noted.get(key)).get("pr_url") != build["pr_url"]:
                _unless_proven(redis, BUILDS, key, _load(pending[key]), build)


def waits(redis: Any, slug: str, tasks: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """By task id, the first running build noted for the task's landing and the last receipt of its check on that
    landing, each empty when there is none."""
    keys = {task["id"]: field_key(slug, task["id"]) for task in tasks}
    builds, receipts = (hash_pages.picked(redis, name, keys.values()) for name in (BUILDS, RECEIPTS))
    found: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for task in tasks:
        build, receipt = (_load(kept.get(keys[task["id"]])) for kept in (builds, receipts))
        landed = task.get("pr_url") or ""
        answered = receipt.get("pr_url") == landed and receipt.get("check") == task.get(FIELD)
        found[task["id"]] = (build if build.get("pr_url") == landed else {}, receipt if answered else {})
    return found


def store_receipt(redis: Any, receipt: dict[str, Any]) -> bool:
    key = field_key(receipt["slug"], receipt["task"])
    if not receipt["passed"]:
        return _unless_proven(redis, RECEIPTS, key, receipt, receipt)
    redis.hset(RECEIPTS, key, json.dumps(receipt))
    redis.hdel(PENDING, key)
    redis.hdel(BUILDS, key)
    return True


def record(
    redis: Any,
    session: str,
    kind: str,
    started_ms: int,
    source: Path = SOURCE,
    run: Runner = subprocess.run,
) -> list[dict[str, Any]]:
    from scripts.hive import fresh_receipts

    pending: dict[str, str] = hash_pages.fields(redis, PENDING) if kind == STARTUP else {}
    roots = (
        [source, *(root for _, root in profile_chain.bundle_roots(cast(Any, profile_chain).read_state()))]
        if pending
        else []
    )
    loaded = [(root, found) for root in roots if (found := runtime(root, run)) is not None]
    written: list[dict[str, Any]] = []
    held: dict[str, dict[str, Any]] = {}
    failure: Exception | None = None
    with fresh_receipts.writer(redis) as write:
        for key, raw in pending.items():
            entry = _load(raw)
            if entry.get("check") not in CHECKS:
                continue
            landed: str = entry.get("pr_url", "")
            holding = [found for root, found in loaded if contains(root, found, landed, run)]
            if not holding:
                continue
            found = next((found for found in holding if admits(found, started_ms)), holding[0])
            build = {"repo": found.repo, "revision": found.revision, "published_ms": found.published_ms}
            held[key] = {"pr_url": landed, **build}
            if not admits(found, started_ms):
                continue
            receipt = {
                **entry,
                **build,
                "session": session,
                "started_ms": started_ms,
                **_answer(entry["check"]),
                "at": int(time.time() * 1000),
            }
            try:
                if not write(receipt):
                    continue
            except Exception as error:
                failure = failure or error
                continue
            if receipt["passed"]:
                del held[key]
            written.append(receipt)
    _note_builds(redis, held, pending)
    if failure is not None:
        raise failure
    return written


def reason(task: dict[str, Any]) -> str:
    """The claim hold text for a fix waiting on its fresh session receipt."""
    from scripts.swarm import live_proof

    return live_proof.reason(task) or (
        WAITS.format(check=task.get(FIELD) or "unnamed") if task.get("awaiting") == FRESH else ""
    )
