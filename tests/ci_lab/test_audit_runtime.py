from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_lab import audit, audit_command, audit_runtime, contract, evidence, lab_records, scheduler
from scripts.ci_lab.grade_hash import closed_fields
from scripts.ci_lab.measured_times import MeasuredTimes
from scripts.ci_lab.objects import LocalObjects, unit_path, upload_path
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.scheduler import Flags, Slot, State
from scripts.ci_lab.store import Store, Verdict
from scripts.ci_lab.units import Unit
from scripts.ci_lab.worktrees import START_FETCH_TIMEOUT_S
from tests.ci_lab import test_scheduler as fixtures

HEAD = "a" * 40
BASE = "b" * 40
SOURCE = "grade-v1-" + "c" * 64
RUN = "grade-v1-" + "d" * 64
REPO = "github.com/the-cloud-clockwork/agentihooks"


def key(text: str) -> str:
    return f"test-v1-{hashlib.sha256(text.encode()).hexdigest()}"


@dataclass
class Harness:
    client: Any
    objects: LocalObjects
    store: Store
    queue: Queue
    source: State
    units: tuple[Unit, ...]
    outcome: str = "passed"
    reports: bool = True
    report_seconds: float | None = 2.0
    report_flaky: bool = False
    report_log: bytes | None = b"fresh log"
    finished: list[str] = field(default_factory=list[str])

    def finish(self) -> None:
        for identity in self.queue.pending():
            job = self.queue.job(identity)
            assert job is not None
            assert self.queue.claim(job, "audit-worker", "lease", 1000, 0)
            if self.reports:
                report: dict[str, object] = {"flaky": self.report_flaky}
                if self.report_seconds is not None:
                    report["seconds"] = self.report_seconds
                self.objects.write_once(upload_path(identity, "report"), json.dumps(report).encode())
            if self.report_log is not None:
                self.objects.write_once(upload_path(identity, "log"), self.report_log)
            assert self.queue.finish(job, "lease", self.outcome)
            self.finished.append(identity)

    def lab(self, run: str = RUN) -> audit_runtime.Lab:
        execution = audit_runtime.Execution(self.queue, self.store, self.objects, self.finish, run)
        return audit_runtime.Lab(self.source, self.units, execution)


def _harness(tmp_path: Path, passed: bool = True) -> Harness:
    from tests.store_double import StoreDouble

    client = StoreDouble()
    objects = LocalObjects(tmp_path)
    store = Store(client, objects)
    units = tuple(Unit("test", key(name), (name,), manifest_digest="manifest") for name in ("one", "two"))
    slots = {
        f"test:{unit.key}": Slot(
            "test", unit.key, list(unit.members), outcome="passed" if passed else "failed", manifest_digest="manifest"
        )
        for unit in units
    }
    source = State(
        SOURCE,
        REPO,
        HEAD,
        BASE,
        3,
        "promotion",
        HEAD,
        HEAD,
        Flags(),
        {},
        [],
        gates={"unit": list(slots)},
        units=slots,
        conclusion="success" if passed else "failure",
    )
    for unit in units:
        objects.write_once(unit_path("test", unit.key, "manifest"), b"batch manifest")
        store.put(Verdict("test", unit.key, passed, False, 1.0), {"seconds": 1.0}, b"original")
    evidence.record(objects, scheduler.grade_evidence(source))
    client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(source)))
    return Harness(client, objects, store, Queue(client), source, units)


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return _harness(tmp_path)


def replace_evidence(harness: Harness, folder: Path, document: dict[str, Any]) -> None:
    objects = LocalObjects(folder)
    target = evidence.grade_path(SOURCE)
    for path in harness.objects.keys("lab/"):
        if path != target:
            objects.write_once(path, harness.objects.read(path))
    objects.write_once(target, json.dumps(document).encode())
    harness.objects = objects
    harness.store = Store(harness.client, objects)


@pytest.mark.feature("lab-production-promotion-audit")
def test_suite_requires_the_complete_recorded_promotion_for_the_requested_head(harness: Harness) -> None:
    lab = harness.lab()
    assert lab.suite(HEAD) == tuple(audit.Cached("test", unit.key, HEAD, SOURCE) for unit in harness.units)
    with pytest.raises(ValueError, match="^audit source head differs from requested head$"):
        lab.suite(BASE)
    harness.source.units.pop(f"test:{harness.units[0].key}")
    with pytest.raises(ValueError, match="complete"):
        harness.lab().suite(HEAD)


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize(
    "change,message",
    [
        ("unfinished", "audit needs a completed promotion grade"),
        ("tier", "audit needs a completed promotion grade"),
        ("empty", "audit source does not hold the complete suite"),
        ("duplicate", "audit source does not hold the complete suite"),
        ("gates", "audit source gate inventory is not complete"),
        ("manifest", "audit source inputs differ from the complete suite"),
        ("members", "audit source inputs differ from the complete suite"),
        ("missing cache", "audit source has no cached verdict"),
        ("evidence", "audit source evidence is missing or names another head"),
        ("recorded head", "audit source evidence is missing or names another head"),
        ("recorded run", "audit source evidence is missing or names another head"),
        ("recorded units", "audit source evidence does not hold the complete suite"),
        ("report", "audit source reports are incomplete"),
        ("unit unfinished", "audit source has an unfinished unit"),
    ],
)
def test_suite_refuses_unverifiable_baselines(
    harness: Harness,
    tmp_path: Path,
    change: str,
    message: str,
) -> None:
    if change == "empty":
        harness.units = ()
        harness.source.units.clear()
        harness.source.gates.clear()
        replace_evidence(harness, tmp_path / "empty", asdict(scheduler.grade_evidence(harness.source)))
    elif change.startswith("recorded "):
        recorded = asdict(scheduler.grade_evidence(harness.source))
        if change == "recorded head":
            recorded["inputs"]["head"] = BASE
        elif change == "recorded run":
            recorded["run"] = "other"
        else:
            recorded["units"] = recorded["units"][:-1]
        replace_evidence(harness, tmp_path / "changed", recorded)
    else:
        actions = {
            "unfinished": lambda: setattr(harness.source, "conclusion", ""),
            "tier": lambda: setattr(harness.source, "tier", 2),
            "duplicate": lambda: setattr(harness, "units", (*harness.units, harness.units[0])),
            "gates": lambda: harness.source.gates.update(unit=[]),
            "manifest": lambda: setattr(
                harness, "units", (replace(harness.units[0], manifest_digest="wrong"), *harness.units[1:])
            ),
            "members": lambda: setattr(
                harness, "units", (replace(harness.units[0], members=("wrong",)), *harness.units[1:])
            ),
            "missing cache": lambda: harness.store.disable("test"),
            "evidence": lambda: harness.objects.remove(evidence.grade_path(SOURCE)),
            "report": lambda: harness.objects.remove(unit_path("test", harness.units[0].key, "report")),
            "unit unfinished": lambda: setattr(next(iter(harness.source.units.values())), "outcome", "pending"),
        }
        actions[change]()
    with pytest.raises(ValueError, match=f"^{message}$"):
        harness.lab().suite(HEAD)


@pytest.mark.feature("lab-production-promotion-audit")
def test_audit_uses_fresh_jobs_even_after_the_same_successful_unit_finished(harness: Harness) -> None:
    harness.queue.enqueue(harness.units, HEAD, {}, BASE, HEAD, 3)
    harness.finish()
    original = {identity: harness.queue.job(identity) for identity in harness.finished}
    lab = harness.lab()
    chosen = lab.suite(HEAD)
    result = lab.grade(chosen, audit.Priority.PROMOTION)
    assert result.run == RUN
    assert {verdict.key for verdict in result.verdicts} == {unit.key for unit in harness.units}
    assert all(verdict.passed for verdict in result.verdicts)
    jobs = [harness.queue.job(identity) for identity in harness.finished if identity not in original]
    assert len(jobs) == len(harness.units)
    assert {job.unit.members for job in jobs if job is not None} == {unit.members for unit in harness.units}
    assert all(job is not None and job.rank == 3 and job.base == BASE and job.grader == HEAD for job in jobs)
    assert all(job is not None and job.unit.manifest_digest == "manifest" for job in jobs)
    assert all(
        harness.objects.read(unit_path(job.unit.kind, job.unit.key, "manifest")) == b"batch manifest"
        for job in jobs
        if job is not None
    )
    assert all(harness.queue.job(identity) == job for identity, job in original.items())
    for unit in harness.units:
        assert harness.store.get("test", unit.key) == Verdict("test", unit.key, True, False, 1.0)
        assert harness.objects.read(unit_path("test", unit.key, "log")) == b"original"


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("outcome,reports", [("lost", True), ("passed", False)])
def test_audit_refuses_lost_execution_and_missing_reports(harness: Harness, outcome: str, reports: bool) -> None:
    harness.outcome, harness.reports = outcome, reports
    lab = harness.lab()
    label = "audit job ended without a verdict" if outcome == "lost" else "audit job report is missing"
    with pytest.raises(ValueError, match=rf"^{label}: [0-9a-f]{{40}}:test:test-v1-[0-9a-f]{{64}}$"):
        lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)


@pytest.mark.feature("lab-production-promotion-audit")
def test_fresh_failure_is_compared_before_original_cached_success_changes(harness: Harness) -> None:
    harness.outcome = "failed"
    lab = harness.lab()
    chosen = lab.suite(HEAD)
    result = lab.grade(chosen, audit.Priority.PROMOTION)
    mismatches = audit.mismatches(harness.store, chosen, result)
    assert len(mismatches) == len(harness.units)
    assert all(not verdict.passed for verdict in result.verdicts)
    assert all(
        harness.store.get("test", unit.key) == Verdict("test", unit.key, True, False, 1.0) for unit in harness.units
    )


@pytest.mark.feature("lab-production-promotion-audit")
def test_audit_cannot_reuse_its_own_finished_job_identity(harness: Harness) -> None:
    first = harness.lab()
    first.grade(first.suite(HEAD), audit.Priority.PROMOTION)
    with pytest.raises(ValueError, match="^audit job identity was already used$"):
        second = harness.lab()
        second.grade(second.suite(HEAD), audit.Priority.PROMOTION)


@pytest.mark.feature("lab-production-promotion-audit")
def test_missing_hit_history_cannot_be_reported_as_an_empty_sample(harness: Harness) -> None:
    with pytest.raises(ValueError, match="hit"):
        harness.lab().hits("2026-11-29")


@dataclass
class Tasks:
    added: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def add_task(self, slug: str, fields: dict[str, Any], by: str) -> None:
        self.added.append(fields)


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("outcome,exit_code", [("passed", 0), ("failed", 1)])
@pytest.mark.parametrize("url", ["http://lab:8800", "https://labX/"])
def test_command_publishes_real_fresh_evidence_and_files_mismatches(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outcome: str,
    exit_code: int,
    url: str,
) -> None:
    from unittest.mock import Mock

    from scripts.ci_lab import service

    harness.outcome = outcome
    lab, tasks = harness.lab(), Tasks()
    runtime = audit_command.Runtime(audit.Ports(harness.store, lab, tasks, "crew"), lab)
    seen: list[audit_command.Options] = []

    def build(options: audit_command.Options, environ: Any) -> audit_command.Runtime:
        seen.append(options)
        assert environ == {}
        return runtime

    monkeypatch.setattr(audit_command, "build", build)
    argv = ["--head", HEAD, "--run", SOURCE, "--repo", REPO, "--ledger", "crew", "--url", url]
    assert audit_command.main(argv, {}) == exit_code
    output = json.loads(capsys.readouterr().out)
    conclusion = "success" if exit_code == 0 else "failure"
    target = url[:-1] if url.endswith("/") else url
    assert output == {
        "run": RUN,
        "source_run": SOURCE,
        "head": HEAD,
        "conclusion": conclusion,
        "report": f"lab/grades/{RUN}/audit.json",
        "url": f"{target}/grades/{HEAD}",
    }
    report = json.loads(harness.objects.read(output["report"]))
    state = scheduler.parse_grade(harness.client.get(scheduler.GRADES + RUN))
    assert report == {
        "run": RUN,
        "source_run": SOURCE,
        "head": HEAD,
        "conclusion": conclusion,
        "expected": len(harness.units),
        "received": len(harness.units),
        "units": [
            {
                "cached": asdict(audit.Cached("test", original.key, HEAD, SOURCE)),
                "cached_verdict": asdict(Verdict("test", original.key, True, False, 1.0)),
                "fresh": asdict(slot),
            }
            for original, slot in zip(harness.units, state.units.values(), strict=True)
        ],
    }
    assert all(row["fresh"]["key"] != row["cached"]["key"] for row in report["units"])
    assert all(row["fresh"]["outcome"] == outcome for row in report["units"])
    assert state.run == RUN and state.head == HEAD and state.conclusion == conclusion
    assert scheduler.parse_grade(harness.client.get(scheduler.GRADES + SOURCE)) == harness.source
    shown, missing = evidence.show(harness.objects, [RUN])
    assert missing == [] and RUN in shown and HEAD in shown
    reader = scheduler.Scheduler(harness.client, harness.objects, Mock(), scheduler.Settings(frozenset()))
    routes = service.Routes(Mock(), lambda: None, reader.grades_of)
    status, payload = routes.respond("GET", output["url"], b"", None)
    assert status == 200 and payload["head"] == HEAD
    assert any(grade["run"] == RUN for grade in payload["grades"])
    assert seen == [audit_command.Options(HEAD, SOURCE, REPO, "crew", url, 3600.0)]
    assert len(tasks.added) == (1 if exit_code else 0)
    if exit_code:
        assert tasks.added[0]["rank"] == "urgent" and SOURCE in tasks.added[0]["description"]
        assert RUN in tasks.added[0]["description"]
    for slot in state.units.values():
        stored = json.loads(harness.objects.read(unit_path(slot.kind, slot.key, "report")))
        assert stored["verdict"] == asdict(Verdict(slot.kind, slot.key, outcome == "passed", False, 2.0))
        assert stored["report"] == {"flaky": False, "seconds": 2.0}
        assert harness.objects.read(unit_path(slot.kind, slot.key, "log")) == b"fresh log"


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize(
    ("image", "written", "wanted"),
    [
        (None, None, ""),
        ("worker-image", None, "worker-image"),
        ("worker-image", "released-image\n", "released-image"),
    ],
)
def test_command_builds_real_queue_store_and_full_suite_expansion(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    image: str | None,
    written: str | None,
    wanted: str,
) -> None:
    import sys

    from scripts.ci_lab.digests import Toolchain

    seen: dict[str, Any] = {}
    now, sleeps = [10.0], []
    tasks, token = Tasks(), object()
    extra = Unit("mutant", "mutant-v1-" + "e" * 64, ("tests/test_rule.py",), manifest_digest="trace")
    harness.source.units[f"{extra.kind}:{extra.key}"] = Slot(
        extra.kind,
        extra.key,
        list(extra.members),
        outcome="passed",
        manifest_digest=extra.manifest_digest,
    )
    harness.source.gates["mutation"] = [f"{extra.kind}:{extra.key}"]
    times = MeasuredTimes(harness.objects)
    times.note("owner/name", {"tests/test_a.py::test_one": 40.0})
    graded = times.cut("owner/name")
    harness.source.times = graded.copy
    harness.client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(harness.source)))
    environ = {
        contract.GIT_MIRROR: str(tmp_path / "mirror"),
        scheduler.MIRROR_STORE: str(tmp_path / "work"),
    }
    if image is not None:
        environ[scheduler.IMAGE] = image
    if written is not None:
        environ["CI_LAB_IMAGE_FILE"] = str(tmp_path / "image")
        (tmp_path / "image").write_text(written)

    def connect(values: Mapping[str, str]) -> Any:
        assert values is environ
        return harness.client

    def storage(values: Mapping[str, str]) -> LocalObjects:
        assert values is environ
        return harness.objects

    def authenticate(project: str, *, permissions: Mapping[str, str]) -> Any:
        assert project == REPO and permissions == {"contents": "read"}
        return token

    def ledger(*, service: bool) -> Tasks:
        assert service is True
        return tasks

    times.note("owner/name", {"tests/test_a.py::test_one": 90.0})
    times.save("owner/name")

    class Expander:
        measured: Any = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            assert len(args) == 5 and set(kwargs) == {"auth"}
            assert args[0] == tmp_path / "mirror" and args[1] == tmp_path / "work"
            toolchain = args[2]
            assert isinstance(toolchain, Toolchain)
            assert toolchain.interpreter == sys.version.split()[0]
            assert (toolchain.tools, toolchain.lockfile, toolchain.pyproject, toolchain.environment) == ({}, "", "", {})
            assert toolchain.image == wanted
            assert isinstance(args[3], scheduler.StoredManifests) and args[3].objects is harness.objects
            assert args[4]("test", harness.units[0].key) == harness.store.get("test", harness.units[0].key)
            for repository in (
                REPO,
                "the-cloud-clockwork/agentihooks",
                "https://github.com/the-cloud-clockwork/agentihooks",
            ):
                assert kwargs["auth"](repository) is token

        def mirror(self, repo: str) -> Any:
            def fetch(sha: str, timeout: float) -> bool:
                seen["filled"] = (repo, sha, timeout)
                return True

            return SimpleNamespace(fetch=fetch)

        def expand(self, request: Any) -> scheduler.Plan:
            assert seen["filled"] == (REPO, HEAD, START_FETCH_TIMEOUT_S)
            assert self.measured("owner/name") == (harness.source.times, {"tests/test_a.py::test_one": 40.0})
            seen["request"] = request
            return scheduler.Plan(HEAD, HEAD, {"unit": harness.units, "mutation": (extra,)})

    monkeypatch.setattr(lab_records, "opened", connect)
    monkeypatch.setattr(scheduler, "storage", storage)
    monkeypatch.setattr(scheduler, "MirrorExpander", Expander)
    monkeypatch.setattr(audit_command, "GitHubAppAuth", authenticate)
    monkeypatch.setattr(audit_command, "LedgerClient", ledger)
    monkeypatch.setattr(audit_command.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(audit_command.time, "sleep", sleeps.append)
    options = audit_command.Options(HEAD, SOURCE, REPO, "crew", "http://lab:8800", 10.0)
    runtime = audit_command.build(options, environ)
    assert runtime.lab.source == harness.source and runtime.lab.expected == (extra, *harness.units)
    assert [unit.manifest_digest for unit in runtime.lab.expected] == [
        extra.manifest_digest,
        *[unit.manifest_digest for unit in harness.units],
    ]
    assert runtime.ports.store.client is harness.client and runtime.ports.store.objects is harness.objects
    assert runtime.ports.slug == "crew" and runtime.ports.lab is runtime.lab and runtime.ports.tasks is tasks
    assert runtime.lab.execution.queue.client is harness.client
    assert runtime.lab.execution.store is runtime.ports.store and runtime.lab.execution.objects is harness.objects
    request = seen["request"]
    assert request.repo == REPO and request.head == HEAD and request.base == BASE
    assert request.tier == audit.Priority.PROMOTION and request.bypass_negative is True
    assert request.actor == "ci-lab-audit"
    assert runtime.lab.execution.run.startswith("grade-v1-") and runtime.lab.execution.run != SOURCE
    runtime.lab.execution.wait()
    assert sleeps == [2.0]
    now[0] = 19.5
    runtime.lab.execution.wait()
    assert sleeps[-1] == 0.5
    now[0] = 20.0
    with pytest.raises(ValueError, match="^audit execution did not complete before its timeout$"):
        runtime.lab.execution.wait()


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("run,repo", [("missing", REPO), (SOURCE, "wrong")])
def test_command_refuses_a_missing_or_unrelated_source_before_expanding(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    run: str,
    repo: str,
) -> None:
    monkeypatch.setattr(lab_records, "opened", lambda environ: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    options = audit_command.Options(HEAD, run, repo, "crew", "http://lab:8800", 10.0)
    message = "audit source grade is missing" if run == "missing" else "audit source repository or head differs"
    with pytest.raises(ValueError, match=f"^{message}$"):
        audit_command.build(options, {})


@pytest.mark.feature("lab-grade-names-its-times")
@pytest.mark.parametrize(
    ("times", "reason"),
    [
        ("", "it names no test times it was cut with"),
        ("lab/cut-times/a--b/1.json.gz", "its test times lab/cut-times/a--b/1.json.gz are gone"),
    ],
)
def test_a_grade_whose_times_cannot_be_read_is_named_not_auditable(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    times: str,
    reason: str,
) -> None:
    harness.source.times = times
    harness.client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(harness.source)))
    monkeypatch.setattr(lab_records, "opened", lambda environ: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    argv = ["--head", HEAD, "--run", SOURCE, "--repo", REPO, "--ledger", "crew", "--url", "http://lab:8800"]
    assert audit_command.main(argv, {}) == 2
    shown = capsys.readouterr()
    assert (shown.out, shown.err) == ("", f"audit source is not auditable: {reason}\n")
    assert harness.queue.pending() == []


@pytest.mark.feature("lab-grade-names-its-times")
@pytest.mark.parametrize(
    "stored", [b"", b"no gzip", gzip.compress(b"{}", mtime=0)[:-9], gzip.compress(b"no json", mtime=0)]
)
def test_a_grade_whose_times_are_damaged_is_named_not_auditable(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, stored: bytes
) -> None:
    path = "lab/cut-times/a--b/1.json.gz"
    harness.objects.write_once(path, stored)
    harness.source.times = path
    harness.client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(harness.source)))
    monkeypatch.setattr(lab_records, "opened", lambda environ: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    options = audit_command.Options(HEAD, SOURCE, REPO, "crew", "http://lab:8800", 10.0)
    with pytest.raises(ValueError, match=f"^audit source is not auditable: its test times {path} cannot be read$"):
        audit_command.build(options, {})


def graded_before_the_times_moved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Harness, dict[str, str]]:
    """Return a harness whose finished push grade was cut before the times moved, and the audit's environment."""
    (tmp_path / "git").mkdir()
    harness = _harness(tmp_path / "objects")
    suite = fixtures._suite(tmp_path / "git", fixtures.DELIVERY["lab"])
    head = fixtures._commit(suite.repo, {".test_durations": "{}"})
    request = suite.request(audit.Priority.PROMOTION, head)
    slow = {fixtures.FIRST_TEST: 45.0, fixtures.OTHER_TEST: 40.0, fixtures.SECOND_TEST: 1.0}
    slug, times = scheduler.repository_slug(request.repo), MeasuredTimes(harness.objects)
    times.note(slug, slow)
    expander = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path / "git")
    expander.measured = times.cut
    plan = expander.expand(request)
    units = [unit for group in plan.gates.values() for unit in group]
    assert len(plan.gates["unit"]) == len(slow)
    for unit in units:
        harness.store.put(Verdict(unit.kind, unit.key, True, False, 1.0), {"seconds": 1.0}, b"log")
    slots = {
        f"{unit.kind}:{unit.key}": Slot(
            unit.kind, unit.key, list(unit.members), outcome="passed", manifest_digest=unit.manifest_digest
        )
        for unit in units
    }
    source = replace(
        harness.source,
        run=RUN,
        repo=request.repo,
        lane="dev",
        started_ms=5,
        head=head,
        base=request.base,
        units=slots,
        gates={gate: [f"{unit.kind}:{unit.key}" for unit in group] for gate, group in plan.gates.items()},
        times=plan.times,
    )
    evidence.record(harness.objects, scheduler.grade_evidence(source))
    harness.client.hset(scheduler.GRADES + RUN, mapping=closed_fields(asdict(source)))

    times.note(slug, dict.fromkeys(slow, 1.0))
    times.save(slug)
    assert len(expander.expand(request).gates["unit"]) == 1

    def expanding(*args: Any, **kwargs: Any) -> scheduler.MirrorExpander:
        return expander

    monkeypatch.setattr(lab_records, "opened", lambda environ: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    monkeypatch.setattr(scheduler, "MirrorExpander", expanding)
    monkeypatch.setattr(audit_command, "LedgerClient", lambda service: Tasks())
    harness.source, harness.units = source, tuple(units)
    return harness, {contract.GIT_MIRROR: str(tmp_path), scheduler.MIRROR_STORE: str(tmp_path)}


@pytest.mark.feature("lab-grade-names-its-times")
def test_the_audit_takes_a_grade_cut_before_the_times_moved_and_refuses_one_that_lacks_a_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, environ = graded_before_the_times_moved(tmp_path, monkeypatch)
    head = harness.source.head
    options = audit_command.Options(head, RUN, harness.source.repo, "crew", "http://lab:8800", 10.0)
    lab = audit_command.build(options, environ).lab
    assert {cached.key for cached in lab.suite(head)} == {unit.key for unit in harness.units}

    lab.source.units.popitem()
    with pytest.raises(ValueError, match="^audit source does not hold the complete suite$"):
        lab.suite(head)


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("change", ["disable", "delete"])
def test_command_compares_captured_verdicts_after_the_live_cache_disappears(
    harness: Harness,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    from scripts.ci_lab.store import INDEX

    harness.outcome = "failed"
    lab, tasks = harness.lab(), Tasks()

    def finish() -> None:
        harness.finish()
        if change == "disable":
            harness.store.disable("test")
        else:
            for unit in harness.units:
                harness.client.delete(f"{INDEX}test:{unit.key}")

    lab.execution = replace(lab.execution, wait=finish)
    runtime = audit_command.Runtime(audit.Ports(harness.store, lab, tasks, "crew"), lab)
    options = audit_command.Options(HEAD, SOURCE, REPO, "crew", "http://lab:8800", 10.0)
    assert audit_command.run(options, runtime) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["conclusion"] == "failure"
    report = json.loads(harness.objects.read(output["report"]))
    assert len(report["units"]) == report["expected"] == report["received"] == len(harness.units)
    assert all(
        row["cached_verdict"]["passed"] is True and row["fresh"]["outcome"] == "failed" for row in report["units"]
    )
    assert len(tasks.added) == 1


@pytest.mark.feature("lab-production-promotion-audit")
def test_completed_failing_promotion_is_a_valid_baseline(tmp_path: Path) -> None:
    harness = _harness(tmp_path, passed=False)
    harness.outcome = "failed"
    lab = harness.lab()
    chosen = lab.suite(HEAD)
    assert chosen == tuple(audit.Cached("test", unit.key, HEAD, SOURCE) for unit in harness.units)
    result = lab.grade(chosen, audit.Priority.PROMOTION)
    assert all(verdict.passed is False and verdict.flaky is False for verdict in result.verdicts)


@pytest.mark.feature("lab-production-promotion-audit")
def test_snapshot_refuses_a_baseline_lost_while_it_is_captured(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import Counter

    original = harness.store.get
    calls: Counter[str] = Counter()

    def get(kind: str, key: str, *, bypass_negative: bool = False) -> Verdict | None:
        calls[key] += 1
        return original(kind, key, bypass_negative=bypass_negative) if calls[key] == 1 else None

    monkeypatch.setattr(harness.store, "get", get)
    with pytest.raises(ValueError, match="^audit baseline disappeared before execution$"):
        harness.lab().snapshot()
    assert harness.queue.pending() == []


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("change", ["tier", "units"])
def test_grade_refuses_a_partial_suite_or_another_priority(harness: Harness, change: str) -> None:
    lab = harness.lab()
    units = lab.suite(HEAD)
    tier = audit.Priority.QUEUE if change == "tier" else audit.Priority.PROMOTION
    if change == "units":
        units = units[:1]
    with pytest.raises(ValueError, match="^audit must grade the complete suite in the promotion class$"):
        lab.grade(units, tier)
    assert harness.queue.pending() == []


@pytest.mark.feature("lab-production-promotion-audit")
def test_grade_refuses_a_partial_enqueue(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    def enqueue(*args: Any, **kwargs: Any) -> list[str]:
        return []

    monkeypatch.setattr(harness.queue, "enqueue", enqueue)
    lab = harness.lab()
    with pytest.raises(ValueError, match="^audit did not submit every fresh job$"):
        lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)


@pytest.mark.feature("lab-production-promotion-audit")
def test_missing_job_is_an_explicit_failure(harness: Harness) -> None:
    with pytest.raises(ValueError, match="^audit job is missing$"):
        harness.lab()._collect([f"{HEAD}:test:{key('missing')}"])


@pytest.mark.feature("lab-production-promotion-audit")
def test_completed_jobs_are_collected_before_waiting_for_leased_jobs(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections import Counter

    identities = sorted(harness.queue.enqueue(harness.units, HEAD, {}, BASE, HEAD, 3))
    first, second = (harness.queue.job(identity) for identity in identities)
    assert first is not None and second is not None
    assert harness.queue.claim(first, "worker", "first", 1000, 0)
    assert harness.queue.claim(second, "worker", "second", 1000, 0)
    assert harness.queue.finish(second, "second", "passed")
    visits: Counter[str] = Counter()
    original = harness.queue.jobs

    def jobs(requested: Sequence[str]) -> Any:
        visits.update(requested)
        return original(requested)

    def finish() -> None:
        assert harness.queue.finish(first, "first", "passed")

    monkeypatch.setattr(harness.queue, "jobs", jobs)
    lab = harness.lab()
    lab.execution = replace(lab.execution, wait=finish)
    result = lab._collect(identities)
    assert all(job.outcome == "passed" for job in result)
    assert visits[second.id] == 1


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize(
    "seconds,flaky,outcome,log",
    [
        (2.5, True, "passed", b"worker output"),
        (None, False, "passed", None),
        (2.0, True, "failed", b"failure output"),
    ],
)
def test_worker_reports_and_logs_keep_their_actual_values(
    harness: Harness,
    seconds: float | None,
    flaky: bool,
    outcome: str,
    log: bytes | None,
) -> None:
    harness.report_seconds, harness.report_flaky = seconds, flaky
    harness.outcome, harness.report_log = outcome, log
    lab = harness.lab()
    result = lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)
    assert result.verdicts == tuple(
        Verdict(
            "test", unit.key, outcome == "passed", outcome == "passed" and flaky, 0.0 if seconds is None else seconds
        )
        for unit in harness.units
    )
    assert lab.result is not None
    for slot in lab.result.units.values():
        document = json.loads(harness.objects.read(unit_path(slot.kind, slot.key, "report")))
        wanted: dict[str, object] = {"flaky": flaky}
        if seconds is not None:
            wanted["seconds"] = seconds
        assert document["report"] == wanted
        assert harness.objects.read(unit_path(slot.kind, slot.key, "log")) == (b"" if log is None else log)


@pytest.mark.feature("lab-production-promotion-audit")
def test_audit_evidence_preserves_checkout_and_resets_original_posting_state(
    harness: Harness,
    tmp_path: Path,
) -> None:
    harness.source.merge_base = "f" * 40
    harness.source.graded_commit = "e" * 40
    harness.source.posted = {"unit": ["success", None]}
    harness.source.runs = {"unit": 17}
    harness.source.ref = "refs/original"
    harness.source.superseded = True
    replace_evidence(harness, tmp_path / "source", asdict(scheduler.grade_evidence(harness.source)))
    lab = harness.lab()
    result = lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)
    state = lab.result
    assert state is not None and state.run == result.run
    assert state.posted == {} and state.runs == {} and state.ref == "" and state.superseded is False
    assert state.base == BASE and state.grader == HEAD and state.repo == REPO and state.head == HEAD
    assert state.merge_base == "f" * 40 and state.graded_commit == "e" * 40
    assert set(state.gates) == set(harness.source.gates)
    assert {ref for refs in state.gates.values() for ref in refs} == set(state.units)
    for original, slot in zip(harness.units, state.units.values(), strict=True):
        assert slot.members == list(original.members) and slot.manifest_digest == original.manifest_digest
        assert slot.started is True and slot.held is False
        assert slot.job == f"{HEAD}:{slot.kind}:{slot.key}"
        job = harness.queue.job(slot.job)
        assert job is not None and job.base == "f" * 40 and job.graded_commit == "e" * 40


@pytest.mark.feature("lab-production-promotion-audit")
def test_unfinished_audit_cannot_publish_a_success(harness: Harness) -> None:
    with pytest.raises(ValueError, match="^audit has no completed execution$"):
        harness.lab().publish("success")


@pytest.mark.feature("lab-production-promotion-audit")
def test_report_reads_are_scoped_to_original_units_and_finished_jobs(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import PurePosixPath

    original = harness.objects.keys

    def keys(prefix: str) -> Any:
        allowed = {
            str(PurePosixPath(evidence.grade_path(SOURCE)).parent) + "/",
            *(str(PurePosixPath(unit_path(unit.kind, unit.key, "report")).parent) + "/" for unit in harness.units),
            *(str(PurePosixPath(upload_path(identity, "report")).parent) + "/" for identity in harness.finished),
        }
        assert prefix in allowed
        return original(prefix)

    monkeypatch.setattr(harness.objects, "keys", keys)
    lab = harness.lab()
    result = lab.grade(lab.suite(HEAD), audit.Priority.PROMOTION)
    assert len(result.verdicts) == len(harness.units)


@pytest.mark.feature("lab-production-promotion-audit")
def test_captured_verdicts_are_independent_of_mutable_report_metadata(harness: Harness) -> None:
    lab = harness.lab()
    captured = lab.snapshot()
    lab.baseline.clear()
    assert dict(captured) == {("test", unit.key): Verdict("test", unit.key, True, False, 1.0) for unit in harness.units}


@pytest.mark.feature("lab-production-promotion-audit")
def test_command_refuses_an_empty_expanded_test_suite(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def expand(request: Any) -> scheduler.Plan:
        assert request.tier == audit.Priority.PROMOTION
        return scheduler.Plan(HEAD, HEAD, {})

    harness.source.times = MeasuredTimes(harness.objects).cut("owner/name").copy
    harness.client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(harness.source)))
    monkeypatch.setattr(lab_records, "opened", lambda environ: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    fake = SimpleNamespace(expand=expand, mirror=lambda repo: SimpleNamespace(fetch=lambda sha, timeout: True))
    monkeypatch.setattr(scheduler, "MirrorExpander", lambda *args, **kwargs: fake)
    options = audit_command.Options(HEAD, SOURCE, REPO, "crew", "http://lab:8800", 10.0)
    environment = {
        contract.GIT_MIRROR: str(tmp_path / "mirror"),
        scheduler.MIRROR_STORE: str(tmp_path / "work"),
    }
    with pytest.raises(ValueError, match="^audit full test suite expansion is empty$"):
        audit_command.build(options, environment)
