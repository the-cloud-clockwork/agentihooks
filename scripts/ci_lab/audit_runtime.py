from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace

from scripts.ci_lab import evidence
from scripts.ci_lab.audit import Cached, Regrade
from scripts.ci_lab.objects import Objects, grade_prefix, unit_path, upload_path
from scripts.ci_lab.queue import Job, Queue
from scripts.ci_lab.scheduler import GRADES, Slot, State, grade_evidence
from scripts.ci_lab.store import Store, Verdict
from scripts.ci_lab.units import Priority, Unit


class Baseline(Store):
    def __init__(self, store: Store, verdicts: Sequence[Verdict]) -> None:
        super().__init__(store.client, store.objects)
        self.verdicts = {(verdict.kind, verdict.key): verdict for verdict in verdicts}

    def get(self, kind: str, key: str, *, bypass_negative: bool = False) -> Verdict | None:
        verdict = self.verdicts.get((kind, key))
        return None if verdict is not None and bypass_negative and not verdict.passed else verdict


@dataclass(frozen=True)
class Execution:
    queue: Queue
    store: Store
    objects: Objects
    wait: Callable[[], None]
    run: str


@dataclass
class Lab:
    source: State
    expected: Sequence[Unit]
    execution: Execution
    result: State | None = field(default=None, init=False)
    baseline: dict[tuple[str, str], Verdict] = field(default_factory=dict[tuple[str, str], Verdict], init=False)

    def snapshot(self) -> Store:
        verdicts: list[Verdict] = []
        for unit in self.suite(self.source.head):
            verdict = self.execution.store.get(unit.kind, unit.key)
            if verdict is None:
                raise ValueError("audit baseline disappeared before execution")
            verdicts.append(verdict)
        self.baseline = {(verdict.kind, verdict.key): verdict for verdict in verdicts}
        return Baseline(self.execution.store, verdicts)

    def suite(self, head: str) -> tuple[Cached, ...]:
        if head != self.source.head:
            raise ValueError("audit source head differs from requested head")
        if self.source.tier != Priority.PROMOTION or self.source.conclusion not in {"success", "failure"}:
            raise ValueError("audit needs a completed promotion grade")
        expected = {(unit.kind, unit.key): unit for unit in self.expected}
        actual = {(slot.kind, slot.key): slot for slot in self.source.units.values()}
        if not expected or len(expected) != len(self.expected) or set(expected) != set(actual):
            raise ValueError("audit source does not hold the complete suite")
        refs = {ref for group in self.source.gates.values() for ref in group}
        if refs != set(self.source.units):
            raise ValueError("audit source gate inventory is not complete")
        recorded = evidence.load_grade(self.execution.objects, self.source.run)
        if recorded is None or recorded.inputs.head != head or recorded.run != self.source.run:
            raise ValueError("audit source evidence is missing or names another head")
        if {(unit.kind, unit.key) for unit in recorded.units} != set(expected):
            raise ValueError("audit source evidence does not hold the complete suite")
        if evidence.missing_units(self.execution.objects, recorded.units):
            raise ValueError("audit source reports are incomplete")
        for identity, unit in expected.items():
            slot = actual[identity]
            if slot.outcome not in {"passed", "failed"}:
                raise ValueError("audit source has an unfinished unit")
            if tuple(slot.members) != unit.members or slot.manifest_digest != unit.manifest_digest:
                raise ValueError("audit source inputs differ from the complete suite")
            if self.execution.store.get(unit.kind, unit.key) is None:
                raise ValueError("audit source has no cached verdict")
        return tuple(Cached(unit.kind, unit.key, head, self.source.run) for unit in self.expected)

    def hits(self, day: str) -> tuple[Cached, ...]:
        raise ValueError(f"recorded cache hit history is unavailable for {day}")

    def grade(self, units: Sequence[Cached], tier: Priority) -> Regrade:
        if tier != Priority.PROMOTION or tuple(units) != self.suite(self.source.head):
            raise ValueError("audit must grade the complete suite in the promotion class")
        fresh = tuple(
            replace(
                unit,
                key=f"{unit.kind}-v1-{hashlib.sha256(json.dumps((self.execution.run, unit.kind, unit.key)).encode()).hexdigest()}",
            )
            for unit in self.expected
        )
        identities = [f"{self.source.head}:{unit.kind}:{unit.key}" for unit in fresh]
        if any(job is not None for job in self.execution.queue.jobs(identities)):
            raise ValueError("audit job identity was already used")
        for original, unit in zip(self.expected, fresh, strict=True):
            if original.manifest_digest:
                manifest = self.execution.objects.read(unit_path(original.kind, original.key, "manifest"))
                self.execution.objects.write_once(unit_path(unit.kind, unit.key, "manifest"), manifest)
        added = self.execution.queue.enqueue(
            fresh,
            self.source.head,
            {},
            self.source.merge_base or self.source.base,
            self.source.grader,
            int(tier),
            self.source.graded_commit,
        )
        if added != identities:
            raise ValueError("audit did not submit every fresh job")
        jobs = self._collect(identities)
        verdicts = tuple(self._verdict(original, job) for original, job in zip(self.expected, jobs, strict=True))
        self._record(fresh, jobs)
        return Regrade(self.execution.run, verdicts)

    def _collect(self, identities: Sequence[str]) -> tuple[Job, ...]:
        remaining = set(identities)
        finished: dict[str, Job] = {}
        while remaining:
            for job in self.execution.queue.jobs(sorted(remaining)):
                if job is None:
                    raise ValueError("audit job is missing")
                if job.state in {"pending", "leased"}:
                    continue
                if job.state != "done" or job.outcome not in {"passed", "failed"}:
                    raise ValueError(f"audit job ended without a verdict: {job.id}")
                finished[job.id] = job
                remaining.remove(job.id)
            if remaining:
                self.execution.wait()
        return tuple(finished[identity] for identity in identities)

    def _verdict(self, original: Unit, job: Job) -> Verdict:
        report_path = upload_path(job.id, "report")
        present = set(self.execution.objects.keys(report_path.rsplit("/", 1)[0] + "/"))
        if report_path not in present:
            raise ValueError(f"audit job report is missing: {job.id}")
        raw = self.execution.objects.read(report_path)
        report = json.loads(raw)
        passed = job.outcome == "passed"
        verdict = Verdict(
            original.kind, original.key, passed, passed and bool(report.get("flaky")), float(report.get("seconds", 0.0))
        )
        document = {"report": report, "verdict": asdict(replace(verdict, key=job.unit.key))}
        self.execution.objects.write_once(
            unit_path(job.unit.kind, job.unit.key, "report"), json.dumps(document, sort_keys=True).encode()
        )
        log_path = upload_path(job.id, "log")
        log = self.execution.objects.read(log_path) if log_path in present else b""
        self.execution.objects.write_once(unit_path(job.unit.kind, job.unit.key, "log"), log)
        return verdict

    def _record(self, fresh: Sequence[Unit], jobs: Sequence[Job]) -> None:
        translated = {
            f"{original.kind}:{original.key}": f"{unit.kind}:{unit.key}"
            for original, unit in zip(self.expected, fresh, strict=True)
        }
        slots = {
            f"{job.unit.kind}:{job.unit.key}": Slot(
                job.unit.kind,
                job.unit.key,
                list(job.unit.members),
                job=job.id,
                outcome=job.outcome,
                started=True,
                manifest_digest=job.unit.manifest_digest,
            )
            for job in jobs
        }
        self.result = replace(
            self.source,
            run=self.execution.run,
            units=slots,
            gates={gate: [translated[ref] for ref in refs] for gate, refs in self.source.gates.items()},
            posted={},
            runs={},
            ref="",
            superseded=False,
        )
        evidence.record(self.execution.objects, grade_evidence(self.result))

    def publish(self, conclusion: str) -> str:
        if self.result is None:
            raise ValueError("audit has no completed execution")
        self.result.conclusion = conclusion
        path = grade_prefix(self.execution.run) + "audit.json"
        document = {
            "run": self.execution.run,
            "source_run": self.source.run,
            "head": self.source.head,
            "conclusion": conclusion,
            "expected": len(self.expected),
            "received": len(self.result.units),
            "units": [
                {
                    "cached": asdict(Cached(original.kind, original.key, self.source.head, self.source.run)),
                    "cached_verdict": asdict(self.baseline[(original.kind, original.key)]),
                    "fresh": asdict(slot),
                }
                for original, slot in zip(self.expected, self.result.units.values(), strict=True)
            ],
        }
        self.execution.objects.write_once(path, json.dumps(document).encode())
        self.execution.queue.client.set(GRADES + self.execution.run, json.dumps(asdict(self.result)))
        return path
