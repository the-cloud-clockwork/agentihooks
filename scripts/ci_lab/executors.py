"""Executor adapters of the lab worker pod: each turns a lease into its executor's inputs, runs the executor on trees
the pod cuts from its git mirror and answers the worker with the unit's outcome, a JSON report and its log.

A static unit runs the gate it names from the grader tree's workflow over the head, the base and grader trees bound
read only. A test unit runs its batch on the venv of the head's lockfile digest with the pod's dependency manifest and
flake ledger. A stats or mutant unit runs the mutation runner in the sandbox from a private tree of the head in which
the functions the head changes against the lease's base sit behind trampolines, with the pod's stats cache, kill
memory, unit budget and lane cap; a mutant unit's tests are the ones the stats records of the test files its manifest
names show reaching its function. `agentihooks ci-lab-worker` builds the pod from the worker contract environment and
runs the worker until SIGTERM, serving its metrics registry on the contract metrics port.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import FrameType
from typing import Any, TypeVar

from scripts import ci_cpu_quota, ci_wiring
from scripts.ci_lab import (
    caches,
    contract,
    head_steps,
    metrics,
    node_refresh,
    rule_packs,
    run_mutation,
    run_static,
    run_tests,
    scan_timing,
    venvs,
    worker,
    worker_memory,
    worktrees,
)
from scripts.ci_lab.outcomes import FAILED, MISSING_MANIFEST, PASSED, key_list
from scripts.ci_lab.sandbox import Outcome, PortAllocator, Sandbox, take_peak, tree_peak
from scripts.ci_lab.shared_stats import CALL_SECONDS, Shared
from scripts.ci_lab.static_gates import REGISTRY, SECRETS, WORKFLOW, StaticGate, commit_ids, discover
from scripts.ci_lab.units import Unit
from scripts.ci_lab.venvs import Build
from scripts.ci_lab.worker import Executor, Finished, Lease
from scripts.ci_lab.worktrees import Mirror, Unserved, Worktrees
from scripts.ci_mutation import scope

__all__ = [
    "MUTANT",
    "STATIC",
    "STATS",
    "TEST",
    "Mutation",
    "Pod",
    "Suite",
    "Trees",
    "covering",
    "executors",
    "function_of",
    "gate",
    "lockfile_digest",
    "main",
    "mutation",
    "settings",
    "static",
    "tests",
]

STATIC = "static"
COUNT = "test-count"
TEST = "test"
STATS = run_mutation.STATS
MUTANT = "mutant"
KILLED = "killed"
INPUTS_BASE = "inputs.base"
LEASED_BASE = "CI_LAB_BASE"
MASK = b"***"
REASON_TAIL = 4096
SHORT_VALUE = 6
MUTANT_SUFFIX = "__mutmut_"
OPTIONS = ("-q", "-p", "no:cacheprovider")
WHITELIST = {"LANG": "C.UTF-8"}
TREES = 8
REFRESH_TRIES = 2
Cut = TypeVar("Cut")
FIRST_PORT = 20_000
LAST_PORT = 29_999
PORT_WIDTH = 10
UNIT_TIMEOUT_S = worker.UNIT_TIMEOUT_SECONDS


@dataclass
class Trees:
    """The pod's worktrees behind one lock, since units on several threads cut, share and drop them, with the wait a
    cut takes for the node mirror's next refresh when the mirror refuses its revision."""

    worktrees: Worktrees
    lock: threading.Lock = field(default_factory=threading.Lock)
    watch: Callable[[Path], Callable[[], bool]] | None = None

    def _cut(self, cut: Callable[[], Cut], tries: int | None = None) -> Cut:
        """Run a cut or a fetch under the lock; when the node mirror refuses its revision as unserved, wait outside the
        lock for a refresh of the mirror later than the stamp read before that try and run it again, at most tries
        times, REFRESH_TRIES when none is given, and let the refusal through once no refresh came or none brought the
        revision."""
        watch = self.watch
        for _ in range(REFRESH_TRIES if tries is None else tries):
            if watch is None:
                break
            refreshed = watch(self.worktrees.mirror.node)
            try:
                with self.lock:
                    return cut()
            except Unserved:
                if not refreshed():
                    raise
        with self.lock:
            return cut()

    def hold(self, sha: str, tries: int | None = None) -> bool:
        """Make the revision present in the pod's store and say whether the store fetched it; with no tries the mirror
        is asked once and no refresh is waited for."""
        return self._cut(partial(self.worktrees.mirror.fetch, sha), tries)

    @contextlib.contextmanager
    def shared(self, *heads: str, sealed: bool = True) -> Generator[tuple[list[Path], list[bool]]]:
        """Lease the sealed tree of each revision for the block, or its tree with git's file modes, with whether the
        store fetched each, and release every one it leased."""
        leased: list[str] = []
        try:
            trees: list[Path] = []
            fetched: list[bool] = []
            for head in heads:
                tree, cut = self._cut(partial(self.worktrees.lease, head, sealed))
                trees.append(tree)
                fetched.append(cut)
                leased.append(head)
            yield trees, fetched
        finally:
            for head in leased:
                with self.lock:
                    self.worktrees.release(head, sealed)

    @contextlib.contextmanager
    def owned(self, head: str, base: str) -> Generator[tuple[Path, bool]]:
        """Cut a private writable tree of the revision for the block, with the base its unit compares it against in
        the store and whether the store fetched the revision, and drop it after."""
        tree, fetched = self._cut(partial(self.worktrees.own, head, base))
        try:
            yield tree, fetched
        finally:
            with self.lock:
                self.worktrees.drop(tree)


@dataclass
class Trampolines:
    """The trampolined files of each graded revision and base the pod's mutation units grade, built once in the first
    private tree of the pair and copied into every other, since units on several threads would otherwise each hold
    every mutant of every changed function in the worker's own memory; it keeps the files of the kept pairs it built
    most recently, and a pair's build lock only while a build of the pair runs."""

    kept: int = TREES
    lock: threading.Lock = field(default_factory=threading.Lock)
    built: OrderedDict[tuple[str, str], tuple[dict[str, str], list[str]]] = field(default_factory=OrderedDict)
    building: dict[tuple[str, str], tuple[threading.Lock, int]] = field(default_factory=dict)

    def put(self, tree: Path, base: str, head: str) -> list[str]:
        """Put the functions head changes against base behind their trampolines in tree, building them only when no
        earlier tree of the pair did, and return the names of the mutants written."""
        pair = (head, base)
        with self.lock:
            gate, users = self.building.get(pair, (threading.Lock(), 0))
            self.building[pair] = (gate, users + 1)
        try:
            with gate:
                with self.lock:
                    found = self.built.get(pair)
                if found is None:
                    with worker_memory.stage("trampolines"):
                        names = _trampolined(tree, base, head)
                        files = _rewritten(tree)
                    with self.lock:
                        self.built[pair] = (files, names)
                        while len(self.built) > self.kept:
                            self.built.popitem(last=False)
                    return names
        finally:
            with self.lock:
                gate, users = self.building[pair]
                if users == 1:
                    del self.building[pair]
                else:
                    self.building[pair] = (gate, users - 1)
        files, names = found
        with worker_memory.stage("trampoline-copy"):
            for path, text in files.items():
                (tree / path).write_text(text)
        return names


def _rewritten(tree: Path) -> dict[str, str]:
    """Return the text of every file tree holds changed against its checked out revision."""
    paths = subprocess.check_output(["git", "diff", "--name-only", "-z"], cwd=tree).decode().split("\0")
    return {path: (tree / path).read_text() for path in paths if path}


@dataclass(frozen=True)
class Pod:
    """What every adapter reads: the trees, the folder units run, report and keep venvs in, the sandbox ports and
    whitelist, the unit time limit, the clock that times a unit, the secrets static steps read, by name, and the
    scheduler's bundle port a static unit asks for a lease's graded commit its own store cannot fetch, when it
    serves one, and the node's uv cache a venv build reads offline, when the worker names one, and the stats records
    it shares with the lab's other workers, when it does, and the folder of the Semgrep registry packs a static step
    reads instead of the registry, when it has one."""

    trees: Trees
    root: Path
    ports: PortAllocator
    whitelist: Mapping[str, str]
    timeout: float
    clock: Callable[[], float] = time.monotonic
    secrets: Mapping[str, str] = field(default_factory=dict[str, str])
    bundler: Callable[[str, str, str], bytes | None] | None = None
    trampolines: Trampolines = field(default_factory=Trampolines)
    node_cache: Path | None = None
    records: Shared | None = None
    rule_packs: Path | None = None

    @property
    def runs(self) -> Path:
        """The folder each unit's run, log and report folders sit in."""
        return self.root / "runs"

    @property
    def venvs(self) -> Path:
        """The folder of the venvs built per lockfile digest."""
        return self.root / "venvs"

    @property
    def build(self) -> Build:
        """The sandbox a head's venv build runs in: the pod's ports, whitelist, unit time limit and node uv cache."""
        return Build(self.ports, self.whitelist, self.timeout, self.node_cache)


class ManifestRefused(ValueError):
    pass


@dataclass(frozen=True)
class Suite:
    """The test adapter's input beyond the lease: the flake ledger."""

    flakes: Path


@dataclass(frozen=True)
class Mutation:
    """The mutation adapter's inputs beyond the lease: the stats cache, the kill memory, a unit's time budget and the
    most mutants it grades at once."""

    cache: Path
    killers: Path
    budget: float
    cap: int


def lockfile_digest(tree: Path) -> str:
    """Return the sha256 of the tree's lockfile followed by its excludes list when it has one, the key of its venv."""
    excludes = tree / venvs.EXCLUDES
    excluded = excludes.read_bytes() if excludes.is_file() else b""
    return hashlib.sha256((tree / venvs.LOCKFILE).read_bytes() + excluded).hexdigest()


def _report(root: Path, record: Mapping[str, Any]) -> Path:
    """Write a unit's JSON report into a fresh folder under root, with the peak resident bytes its sandboxed runs on
    this thread reached as peak_memory_bytes and the most all their processes held at one time as
    tree_peak_memory_bytes, and return its path."""
    path = Path(tempfile.mkdtemp(dir=root)) / "report.json"
    together = tree_peak()
    peaks = {"peak_memory_bytes": take_peak(), "tree_peak_memory_bytes": together}
    path.write_text(json.dumps({**record, **peaks, **worker_memory.report()}))
    return path


def gate(grader_tree: Path, name: str) -> StaticGate:
    """Return the gate named name that the grader tree's workflow runs, as the scheduler discovered it."""
    registry = json.loads((grader_tree / REGISTRY).read_text())
    workflow = (grader_tree / WORKFLOW).read_text()
    found = {item.name: item for item in discover(workflow, registry, ci_wiring.load(grader_tree))}
    return found[name]


def _context(lease: Lease, found: StaticGate, secrets: Mapping[str, str]) -> dict[str, str]:
    """The context a static unit's steps read: the head, base and job of the lease as their GitHub fields, the pull
    request event name, attempt and run number 1, and each secret the gate reads by its name, empty when the pod holds
    no secret of that name. github.sha is the lease's graded commit when it names one, the test merge GitHub built
    for the pull request, and its head otherwise; the pull request head stays the head either way."""
    named = {name: secrets.get(name.removeprefix(SECRETS), "") for name in found.reads if name.startswith(SECRETS)}
    return {
        INPUTS_BASE: lease.base,
        **commit_ids(lease.graded_commit, lease.head, lease.base),
        "github.event.inputs.head": "",
        "github.event_name": "pull_request",
        "github.run_id": lease.job,
        "github.run_attempt": "1",
        "github.run_number": "1",
        **named,
    }


def _masked(text: bytes, secrets: Sequence[str]) -> bytes:
    """The text with each secret value replaced by ***, the longest first."""
    for value in sorted(secrets, key=len, reverse=True):
        text = text.replace(value.encode(), MASK)
    return text


def _ensure_graded(pod: Pod, lease: Lease) -> None:
    """Fetch the lease's graded commit into the pod's store, asking the scheduler for a git bundle of it outside
    the pod's tree lock when the node mirror does not carry it and no lab remote serves it, then writing the
    fetched bundle into the store under that lock, as every other write to it. A commit the mirror refused as
    unserved and no bundle brought is held through the trees' wait for the mirror's next refresh."""
    mirror = pod.trees.worktrees.mirror
    try:
        pod.trees.hold(lease.graded_commit, 0)
        return
    except subprocess.CalledProcessError as missing:
        error = missing
    found = pod.bundler(lease.job, lease.token, lease.graded_commit) if pod.bundler is not None else None
    if found is None:
        if not isinstance(error, Unserved):
            raise error
        pod.trees.hold(lease.graded_commit)
        return
    with tempfile.NamedTemporaryFile(suffix=".bundle") as handle:
        Path(handle.name).write_bytes(found)
        ref = f"{lease.graded_commit}:refs/lab/{lease.graded_commit}"
        with pod.trees.lock:
            subprocess.run(
                ["git", "-C", str(mirror.store), "fetch", "--quiet", "--no-write-fetch-head", handle.name, ref],
                check=True,
            )


def static(pod: Pod, lease: Lease, root: Path) -> Finished:
    """Run the static gate the lease names over its head, with its base and grader trees and the context of its lease
    fields and the secrets its steps read, on a view of the venv of the head's lockfile that finds the project in the
    tree it grades, cutting every folder inside root; a test count gate also gets the packages only the base's lock
    names, on its base side alone; a gate whose step rewrites its tree runs in a private tree of
    the head, dropped when it ends, and every other in the shared one; the report counts the git and uv cache lookups
    it made, and each secret value the steps printed reads *** in the log and the summary, as Actions masks it. A
    lease that names a graded commit reads and checks out that test merge instead of the bare head.
    """
    measured = lease.unit.members[0] == scan_timing.BASELINE
    preparing = time.monotonic() if measured else 0.0
    take_peak()
    reading = lease.graded_commit or lease.head
    if lease.graded_commit:
        _ensure_graded(pod, lease)
    with (
        pod.trees.shared(reading, lease.base, lease.grader) as ((head, base, grader), fetched),
        contextlib.ExitStack() as private,
    ):
        found = head_steps.written(lease.unit.members[0], head, grader, gate)
        venv, built = venvs.venv_for(lockfile_digest(head), head, pod.venvs, pod.build)
        context = _context(lease, found, pod.secrets)
        tree = private.enter_context(pod.trees.owned(reading, lease.base))[0] if found.rewrites_tree else head
        viewed = private.enter_context(venvs.graded(venv, tree, root))
        if found.job == COUNT:
            venvs.lend_base(viewed, base, head, lockfile_digest(base), pod.venvs, pod.build)
        packs = {rule_packs.VARIABLE: str(pod.rule_packs)} if pod.rule_packs else {}
        whitelist = {**pod.whitelist, **packs}
        if measured:
            whitelist["PATH"] = scan_timing.instrument(root, run_static.tool_path(viewed, {}))
        options = run_static.Settings(root, viewed, pod.ports, whitelist, pod.timeout, context, slots=lease.slots)
        preparation_seconds = time.monotonic() - preparing if measured else 0.0
        started = pod.clock()
        result = run_static.run(found, tree, base, grader, options)
        seconds = pod.clock() - started
    with worker_memory.stage("static-report"):
        secrets = [value for name, value in context.items() if name.startswith(SECRETS) and value]
        if secrets:
            result.log.write_bytes(_masked(result.log.read_bytes(), secrets))
        summary = _masked(result.report.read_bytes(), secrets).decode()
        record: dict[str, Any] = {
            "gate": result.gate,
            "code": result.code,
            "skipped": result.skipped,
            "summary": summary,
        }
    if measured:
        record["timing"] = scan_timing.report(result.report.parent, preparation_seconds, lease.slots)
    lookups = caches.report(fetched, [built])
    report = _report(root, {**record, "seconds": seconds, caches.KEY: lookups})
    return Finished(PASSED if result.green else FAILED, report, result.log)


def _missing_manifest(root: Path, unit: Unit) -> Finished:
    """Return the explicit failure of a test or mutant unit whose lease carries no stored manifest, with a report
    naming the unit and a log saying so, before any tree, venv or run."""
    report = _report(root, {"missing_manifest": unit.key, "seconds": 0.0})
    log = report.parent / "log.txt"
    log.write_text(f"{unit.key}: missing manifest\n")
    return Finished(MISSING_MANIFEST, report, log)


def tests(pod: Pod, suite: Suite, lease: Lease, root: Path) -> Finished:
    """Run the lease's test batch on its head with the venv of the head's lockfile digest, the manifest and the flake
    ledger, on as many workers as its slots, cutting every attempt and report folder inside root; the report counts
    the git and uv cache lookups it made and carries the flake ledger rows of a batch its retry passed, with the unit
    key as run and the attempt count as run_attempt. The batch runs from the head's tree with git's file modes, which
    its sandbox binds read only, and the venv builds from the sealed one. A lease that names a graded commit runs its
    batch on that test merge instead of the bare head. A lease that names a base has it in the pod's store and in
    the batch's environment as CI_LAB_BASE, since the tree has no origin to read it from."""
    if not lease.unit.manifest_digest:
        raise ManifestRefused(f"{lease.unit.key}: missing manifest digest")
    if not lease.unit.manifest:
        return _missing_manifest(root, lease.unit)
    if hashlib.sha256(lease.unit.manifest.encode()).hexdigest() != lease.unit.manifest_digest:
        raise ManifestRefused(f"{lease.unit.key}: manifest digest mismatch")
    manifest = json.loads(lease.unit.manifest)
    take_peak()
    reading = lease.graded_commit or lease.head
    if lease.graded_commit:
        _ensure_graded(pod, lease)
    whitelist = pod.whitelist
    if lease.base:
        pod.trees.hold(lease.base)
        whitelist = {**whitelist, LEASED_BASE: lease.base}
    with (
        pod.trees.shared(reading) as ((locked,), fetched),
        pod.trees.shared(reading, sealed=False) as ((tree,), _),
    ):
        venv, built = venvs.venv_for(lockfile_digest(locked), locked, pod.venvs, pod.build)
        lab = run_tests.Lab(root, pod.ports, whitelist, manifest, suite.flakes, pod.timeout, False)
        started = pod.clock()
        verdict = run_tests.run(lease.unit.members, tree, venv, lease.slots, lab)
        seconds = pod.clock() - started
    record = {
        "flaky": verdict.flaky,
        "outside": list(verdict.outside),
        "durations": dict(verdict.durations),
        "attempts": verdict.attempts,
        "seconds": seconds,
        caches.KEY: caches.report(fetched, [built]),
        "flakes": [{**row, "run": lease.unit.key, "run_attempt": verdict.attempts} for row in verdict.flakes],
    }
    return Finished(verdict.outcome, _report(root, record), verdict.log)


def _trampolined(tree: Path, base: str, head: str) -> list[str]:
    """Put the functions head changes against base behind their trampolines in the tree and return the names of the
    mutants written."""
    changes = scope.changes_since(tree, base, head)
    return [name for path in sorted(changes) for name in run_mutation.trampoline(tree, path, changes[path])]


def _traced(unit: Unit, written: Sequence[str]) -> list[str]:
    """Return the test files a mutant unit's manifest names for its stats, refusing a unit with a member the tree holds
    behind no trampoline."""
    missing = sorted(set(unit.members).difference(written))
    if missing:
        raise ValueError(f"mutant unit {unit.key} names mutants its tree holds behind no trampoline: {missing}")
    return json.loads(unit.manifest)


def function_of(mutant: str) -> str:
    """Return the function a mutant name mutates."""
    return mutant.rpartition(MUTANT_SUFFIX)[0]


def covering(records: Sequence[Mapping[str, Any]], function: str) -> dict[str, float]:
    """Return each test a stats record shows reaching the function, with the seconds that record measured it."""
    return {test: record["durations"][test] for record in records for test in record["tests"].get(function, [])}


def _run(
    pod: Pod, root: Path, grader: Path, venv: Path, request: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, Outcome]:
    """Run one mutation runner request in the sandbox from the grader tree, bound read only, so the grader's copy of
    the runner grades the tree the request names, on the tool path of a test unit; the result is None when the runner
    failed."""
    folder = Path(tempfile.mkdtemp(dir=root))
    source, output = folder / "request.json", folder / "result.json"
    source.write_text(json.dumps(request))
    whitelist = {**pod.whitelist, "PATH": run_static.tool_path(venv, pod.whitelist)}
    box = Sandbox(root, grader, pod.ports, whitelist, (grader,))
    argv = [str(venv / "bin" / "python"), "-m", run_mutation.__name__, str(source), str(output)]
    outcome = box.run(argv, pod.timeout)
    with worker_memory.stage("mutation-report"):
        return (json.loads(output.read_text()) if outcome.code == 0 else None), outcome


def _without_values(text: str, env: Mapping[str, str]) -> str:
    """Return the text with each value of env replaced by ***, the longest first: one under SHORT_VALUE characters only
    as a whole word, and one of a single character only after its name, since 1 also stands for other things."""
    mask = MASK.decode()
    for name, value in sorted(env.items(), key=lambda item: len(item[1]), reverse=True):
        if len(value) >= SHORT_VALUE:
            text = text.replace(value, mask)
        elif value:
            before = rf"\b{re.escape(name)}\W{{1,4}}" if len(value) == 1 else r"(?<!\w)"
            text = re.sub(rf"({before}){re.escape(value)}(?!\w)", rf"\1{mask}", text)
    return text


def _reason(ran: Outcome, limit: float, living: Sequence[str]) -> str:
    """Return why a mutation unit failed: the exit code of its last run, the limit that stopped it or the mutants
    living, then the last lines of the run's output, at most REASON_TAIL characters, with no value of its
    environment."""
    if ran.code is None:
        ended = f"stopped at its limit of {limit:g} seconds"
    elif ran.code:
        ended = f"exit code {ran.code}"
    else:
        ended = f"not killed: {key_list(living)}"
    output = _without_values(ran.log.read_text(errors="replace"), ran.env).rstrip()
    tail = output[-REASON_TAIL:]
    if len(output) > REASON_TAIL and output[-REASON_TAIL - 1] != "\n":
        tail = tail.partition("\n")[2] or tail
    return f"{ended}\n{tail}".rstrip()


def _recorded(
    pod: Pod, settings: Mutation, lease: Lease, root: Path, grader: Path, venv: Path, request: Mapping[str, Any]
) -> tuple[dict[str, Any] | None, Outcome]:
    """Run a stats request. In a pod that shares records the runner first names the ones it lacks, which come from the
    object store where another worker stored them, and the records this run makes are stored for the others, also when it
    failed or was stopped, since the runner keeps each batch it finished; a run that cannot name them, or a store that
    answers nothing, only leaves more to trace."""
    if pod.records is None:
        return _run(pod, root, grader, venv, request)
    asked, ran = _run(pod, root, grader, venv, {**request, "share": True})
    if asked is not None and "wanted" not in asked:
        return asked, ran
    lacking = pod.records.fetch(lease.job, lease.token, settings.cache, asked["wanted"] if asked else ())
    result, ran = _run(pod, root, grader, venv, request)
    pod.records.publish(lease.job, lease.token, settings.cache, lacking)
    return result, ran


def mutation(pod: Pod, settings: Mutation, lease: Lease, root: Path) -> Finished:
    """Run a stats unit with the tree as root and the stats cache, or a mutant unit with the kill memory, budget, cap
    and the tests the stats records of the test files its manifest names show reaching its function, in a private
    tree of the head that holds behind trampolines the functions the head changes against the lease's base,
    graded by the grader tree's copy of the mutation runner, cutting every request and report folder inside root. It
    runs on a view of the venv that finds the project in that private tree, as a test unit does;
    the report counts the git and uv cache lookups it made and, of a failed unit alone, carries its reason. A lease
    that names a graded commit runs in that commit's tree and traces its changes against the lease's base instead of
    the bare head. A mutant unit whose lease carries no manifest ends missing_manifest before any of that."""
    unit = lease.unit
    if unit.kind == MUTANT and not unit.manifest:
        return _missing_manifest(root, unit)
    take_peak()
    reading = lease.graded_commit or lease.head
    if lease.graded_commit:
        _ensure_graded(pod, lease)
    with (
        pod.trees.shared(lease.grader) as ((grader,), shared),
        pod.trees.owned(reading, lease.base) as (tree, fetched),
        contextlib.ExitStack() as private,
    ):
        venv, built = venvs.venv_for(lockfile_digest(tree), tree, pod.venvs, pod.build)
        viewed = private.enter_context(venvs.graded(venv, tree, root))
        written = pod.trampolines.put(tree, lease.base, reading)
        files = list(unit.members) if unit.kind == STATS else _traced(unit, written)
        started = pod.clock()
        named = {"kind": unit.kind, "key": unit.key, "options": list(OPTIONS), "tree": str(tree)}
        stats = {**named, "kind": STATS, "root": str(tree), "cache": str(settings.cache)}
        result, ran = _recorded(pod, settings, lease, root, grader, viewed, {**stats, "members": files})
        if result is not None and unit.kind == MUTANT:
            tests = covering(result["stats"], function_of(unit.members[0]))
            graded = {"members": list(unit.members), "killers": str(settings.killers), "tests": tests}
            limits = {"budget": settings.budget, "cap": settings.cap}
            result, ran = _run(pod, root, grader, viewed, {**named, **graded, **limits})
        seconds = pod.clock() - started
    rows = (result or {}).get("rows", ())
    living = [f"{row['name']} {row['status']}" for row in rows if row["status"] != KILLED]
    passed = result is not None and not living
    lookups = caches.report([*shared, fetched], [built])
    record = {**(result or {}), "seconds": seconds, caches.KEY: lookups}
    if not passed:
        record["reason"] = _reason(ran, pod.timeout, living)
    return Finished(PASSED if passed else FAILED, _report(root, record), ran.log)


def executors(pod: Pod, suite: Suite, settings: Mutation) -> dict[str, Executor]:
    """Return the adapter of every unit kind the pod runs."""
    graded = partial(mutation, pod, settings)
    return {STATIC: partial(static, pod), TEST: partial(tests, pod, suite), STATS: graded, MUTANT: graded}


def settings(environ: Mapping[str, str]) -> tuple[Pod, Suite, Mutation]:
    """Return the pod, suite and mutation settings the worker contract environment names. The pod's whitelist gains the
    browser path of the worker image when the environment names one, so every unit finds Chromium."""
    allowed = worker.environment(environ)
    root = Path(allowed[contract.WORK_ROOT])
    node = Path(allowed[contract.GIT_MIRROR])
    mirror = Mirror(node, root / "store", str(node), worktrees.lab(allowed), allowed.get(contract.REPOSITORY, ""))
    trees = Trees(Worktrees(mirror, root / "trees", 2 * TREES), watch=node_refresh.watch)
    ports = PortAllocator(FIRST_PORT, LAST_PORT, PORT_WIDTH)
    prefix = contract.SECRET_PREFIX
    secrets = {name.removeprefix(prefix): value for name, value in allowed.items() if name.startswith(prefix)}
    bundler = worker.Client(allowed[contract.SCHEDULER_URL]).bundle
    cache = allowed.get(contract.UV_CACHE_DIR)
    node_cache = Path(cache) if cache else None
    browsers = {contract.BROWSERS: allowed[contract.BROWSERS]} if contract.BROWSERS in allowed else {}
    whitelist = {**WHITELIST, **browsers}
    records = Shared(worker.Client(allowed[contract.SCHEDULER_URL], CALL_SECONDS))
    pod = Pod(
        trees,
        root,
        ports,
        whitelist,
        UNIT_TIMEOUT_S,
        secrets=secrets,
        bundler=bundler,
        node_cache=node_cache,
        records=records,
        rule_packs=rule_packs.beside(node),
    )
    for folder in (pod.runs, pod.venvs):
        folder.mkdir(parents=True, exist_ok=True)
    suite = Suite(Path(allowed[contract.FLAKES]))
    budget, cap = float(allowed[contract.MUTATION_BUDGET]), int(allowed[contract.MUTATION_CAP])
    return pod, suite, Mutation(Path(allowed[contract.MUTATION_CACHE]), Path(allowed[contract.KILLERS]), budget, cap)


def _observe_node_mirror(registry: metrics.Registry, mirror: Path, node: str) -> None:
    """Set the node mirror age of node from the mirror's fetched-at stamp at the wall clock of this scrape."""
    metrics.observe_mirror(registry, mirror, int(time.time() * 1000), node)


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run the worker over the adapters until SIGTERM stops it, then let its running units drain; the contract
    metrics port serves the worker's registry until the drain ends, observing the node mirror age at each scrape
    when the pod names its node. The work root is emptied first, so a restart on another image starts from an empty
    root as a new pod would."""
    argparse.ArgumentParser(prog="agentihooks ci-lab-worker").parse_args(argv)
    early: list[int] = []

    def stop_early(signum: int, frame: FrameType | None) -> None:
        """Remember a SIGTERM that arrives before the worker is built."""
        early.append(signum)

    signal.signal(signal.SIGTERM, stop_early)
    worktrees.empty(Path(worker.environment(environ)[contract.WORK_ROOT]))
    pod, suite, graded = settings(environ)
    cpus = os.cpu_count() or 1
    service = worker.build(
        environ, executors(pod, suite, graded), socket.gethostname(), cpus, ci_cpu_quota.quota_cpus(), pod.runs
    )

    def stop(signum: int, frame: FrameType | None) -> None:
        """Stop leasing once SIGTERM arrives."""
        service.stop()

    signal.signal(signal.SIGTERM, stop)
    if early:
        service.stop()
    registry = metrics.Registry()
    node = worker.environment(environ).get(contract.NODE_NAME)
    observe = (partial(_observe_node_mirror, registry, pod.trees.worktrees.mirror.node, node),) if node else ()
    with metrics.serve_registry("", contract.METRICS_PORT, registry, *observe) as exposition:
        threading.Thread(target=exposition.serve_forever).start()
        try:
            service.run()
        finally:
            exposition.shutdown()
    return 0
