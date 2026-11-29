from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import fakeredis
import pytest

from scripts.ci_lab import audit, audit_runtime, evidence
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
        store.put(Verdict("test", unit.key, True, False, 1.0), {"seconds": 1.0}, b"original")
    evidence.record(objects, _evidence(source))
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
