from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import audit, audit_command, audit_runtime, contract, evidence, scheduler
from scripts.ci_lab.objects import LocalObjects, unit_path, upload_path
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.scheduler import Flags, Slot, State, _evidence
from scripts.ci_lab.store import Store, Verdict
from scripts.ci_lab.units import Unit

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
    finished: list[str] = field(default_factory=list[str])

    def finish(self) -> None:
        for identity in self.queue.pending():
            job = self.queue.job(identity)
            assert job is not None
            assert self.queue.claim(job, "audit-worker", "lease", 1000, 0)
            if self.reports:
                report = {"seconds": 2.0, "flaky": False}
                self.objects.write_once(upload_path(identity, "report"), json.dumps(report).encode())
            assert self.queue.finish(job, "lease", self.outcome)
            self.finished.append(identity)

    def lab(self, run: str = RUN) -> audit_runtime.Lab:
        execution = audit_runtime.Execution(self.queue, self.store, self.objects, self.finish, run)
        return audit_runtime.Lab(self.source, self.units, execution)


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    import fakeredis

    client = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    objects = LocalObjects(tmp_path)
    store = Store(client, objects)
    units = tuple(Unit("test", key(name), (name,), manifest_digest="manifest") for name in ("one", "two"))
    slots = {
        f"test:{unit.key}": Slot("test", unit.key, list(unit.members), outcome="passed", manifest_digest="manifest")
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
        conclusion="success",
    )
    for unit in units:
        objects.write_once(unit_path("test", unit.key, "manifest"), b"batch manifest")
        store.put(Verdict("test", unit.key, True, False, 1.0), {"seconds": 1.0}, b"original")
    evidence.record(objects, _evidence(source))
    client.set(scheduler.GRADES + SOURCE, json.dumps(asdict(source)))
    return Harness(client, objects, store, Queue(client), source, units)


@pytest.mark.feature("lab-production-promotion-audit")
def test_suite_requires_the_complete_recorded_promotion_for_the_requested_head(harness: Harness) -> None:
    lab = harness.lab()
    assert lab.suite(HEAD) == tuple(audit.Cached("test", unit.key, HEAD, SOURCE) for unit in harness.units)
    with pytest.raises(ValueError, match="head"):
        lab.suite(BASE)
    harness.source.units.pop(f"test:{harness.units[0].key}")
    with pytest.raises(ValueError, match="complete"):
        harness.lab().suite(HEAD)


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("change", ["unfinished", "tier", "empty", "manifest", "missing cache", "evidence"])
def test_suite_refuses_unverifiable_baselines(harness: Harness, change: str) -> None:
    if change == "unfinished":
        harness.source.conclusion = ""
    elif change == "tier":
        harness.source.tier = 2
    elif change == "empty":
        harness.units = ()
    elif change == "manifest":
        harness.units = (replace(harness.units[0], manifest_digest="wrong"), *harness.units[1:])
    elif change == "missing cache":
        harness.store.disable("test")
    else:
        harness.objects.remove(evidence.grade_path(SOURCE))
    with pytest.raises(ValueError):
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
    with pytest.raises(ValueError):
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
    with pytest.raises(ValueError, match="audit"):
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
def test_command_publishes_real_fresh_evidence_and_files_mismatches(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outcome: str,
    exit_code: int,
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
    argv = ["--head", HEAD, "--run", SOURCE, "--repo", REPO, "--ledger", "crew", "--url", "http://lab:8800"]
    assert audit_command.main(argv, {}) == exit_code
    output = json.loads(capsys.readouterr().out)
    conclusion = "success" if exit_code == 0 else "failure"
    assert output == {
        "run": RUN,
        "source_run": SOURCE,
        "head": HEAD,
        "conclusion": conclusion,
        "report": f"lab/grades/{RUN}/audit.json",
        "url": f"http://lab:8800/grades/{HEAD}",
    }
    report = json.loads(harness.objects.read(output["report"]))
    assert report["expected"] == report["received"] == len(harness.units)
    assert report["source_run"] == SOURCE and report["conclusion"] == conclusion
    assert {row["cached"]["key"] for row in report["units"]} == {unit.key for unit in harness.units}
    assert all(row["fresh"]["key"] != row["cached"]["key"] for row in report["units"])
    assert all(row["fresh"]["outcome"] == outcome for row in report["units"])
    state = scheduler._parse(harness.client.get(scheduler.GRADES + RUN))
    assert state.run == RUN and state.head == HEAD and state.conclusion == conclusion
    assert scheduler._parse(harness.client.get(scheduler.GRADES + SOURCE)) == harness.source
    shown, missing = evidence.show(harness.objects, [RUN])
    assert missing == [] and RUN in shown and HEAD in shown
    reader = scheduler.Scheduler(harness.client, harness.objects, Mock(), scheduler.Settings(frozenset()))
    routes = service.Routes(Mock(), lambda: None, reader.grades_of)
    status, payload = routes.respond("GET", output["url"], b"", None)
    assert status == 200 and payload["head"] == HEAD
    assert any(grade["run"] == RUN for grade in payload["grades"])
    assert len(seen) == 1 and seen[0].timeout == 3600.0
    assert len(tasks.added) == (1 if exit_code else 0)
    if exit_code:
        assert tasks.added[0]["rank"] == "urgent" and SOURCE in tasks.added[0]["description"]
        assert RUN in tasks.added[0]["description"]
    for slot in state.units.values():
        stored = json.loads(harness.objects.read(unit_path(slot.kind, slot.key, "report")))
        assert stored["verdict"]["key"] == slot.key
        assert stored["verdict"]["passed"] == (outcome == "passed")


@pytest.mark.feature("lab-production-promotion-audit")
def test_command_builds_real_queue_store_and_full_suite_expansion(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import redis

    seen: dict[str, Any] = {}
    now, sleeps = [10.0], []

    class Expander:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen["expander"] = args
            seen["auth"] = kwargs["auth"]

        def expand(self, request: Any) -> scheduler.Plan:
            seen["request"] = request
            return scheduler.Plan(HEAD, HEAD, {"unit": harness.units})

    monkeypatch.setattr(redis.Redis, "from_url", lambda *args, **kwargs: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    monkeypatch.setattr(scheduler, "MirrorExpander", Expander)
    monkeypatch.setattr(audit_command, "LedgerClient", lambda **kwargs: Tasks())
    monkeypatch.setattr(audit_command.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(audit_command.time, "sleep", sleeps.append)
    options = audit_command.Options(HEAD, SOURCE, REPO, "crew", "http://lab:8800", 10.0)
    environ = {
        "CI_LAB_REDIS_URL": "redis://lab/0",
        contract.GIT_MIRROR: str(tmp_path / "mirror"),
        scheduler.MIRROR_STORE: str(tmp_path / "work"),
    }
    runtime = audit_command.build(options, environ)
    assert runtime.lab.source == harness.source
    assert runtime.lab.expected == harness.units
    assert runtime.ports.store.client is harness.client and runtime.ports.slug == "crew"
    request = seen["request"]
    assert request.repo == REPO and request.head == HEAD and request.base == BASE
    assert request.tier == audit.Priority.PROMOTION and request.bypass_negative is True
    assert runtime.lab.execution.run.startswith("grade-v1-") and runtime.lab.execution.run != SOURCE
    runtime.lab.execution.wait()
    assert sleeps == [2.0]
    now[0] = 21.0
    with pytest.raises(ValueError, match="timeout"):
        runtime.lab.execution.wait()


@pytest.mark.feature("lab-production-promotion-audit")
@pytest.mark.parametrize("run,repo", [("missing", REPO), (SOURCE, "wrong")])
def test_command_refuses_a_missing_or_unrelated_source_before_expanding(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    run: str,
    repo: str,
) -> None:
    import redis

    monkeypatch.setattr(redis.Redis, "from_url", lambda *args, **kwargs: harness.client)
    monkeypatch.setattr(scheduler, "storage", lambda environ: harness.objects)
    options = audit_command.Options(HEAD, run, repo, "crew", "http://lab:8800", 10.0)
    with pytest.raises(ValueError):
        audit_command.build(options, {"CI_LAB_REDIS_URL": "redis://lab/0"})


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
