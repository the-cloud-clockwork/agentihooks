"""What a completed lab check run says of its units: how many failed, were lost and passed, and for each failed or lost
unit its key and a link to the stored report, or to a record of why it stored no verdict.

`keep` writes that record to lab/grades/<run>/units/<key>.json as the scheduler collects the unit, and `report` writes
every line of a check to lab/grades/<run>/checks/<check>.txt, which the summary links when it cannot hold them all.
`read` answers those objects, the unit reports and the unit logs, on the scheduler's metrics port, at their own path.
"""

import json
import re
from collections.abc import Sequence
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

from hooks.secrets import redact
from scripts.ci_lab.checks import UnitReport
from scripts.ci_lab.contract import METRICS_PORT
from scripts.ci_lab.objects import Objects, grade_prefix, unit_path
from scripts.ci_lab.outcomes import PASSED, UNGRADED, UNSTORED
from scripts.ci_lab.queue import Job

__all__ = ["address", "keep", "read", "report"]

SERVED = re.compile(
    r"lab/(?:(?!grades/)[a-z]+/[0-9a-f]{64}/(?:report\.json|log\.txt)"
    r"|grades/[A-Za-z0-9-]+/(?:units/[a-z]+-v[0-9]+-[0-9a-f]{64}\.json|checks/[a-z0-9-]+\.txt))"
)
GONE = "the job record was gone when the scheduler collected the unit"


class Graded(Protocol):
    """The grade a unit belongs to."""

    run: str
    superseded: bool


class Final(Protocol):
    """A unit of a grade with its outcome."""

    kind: str
    key: str
    outcome: str


def address(lab: str) -> str:
    """Return the address of the metrics port on the host of the lab url, empty without one."""
    if not lab:
        return ""
    parts = urlsplit(lab)
    host = parts.netloc.rsplit(":", 1)[0] if parts.port is not None else parts.netloc
    return urlunsplit((parts.scheme, f"{host}:{METRICS_PORT}", "", "", ""))


def _records(run: str) -> str:
    return f"{grade_prefix(run)}units/"


def _replace(objects: Objects, path: str, data: bytes) -> None:
    objects.remove(path)
    objects.write_once(path, data)


def keep(objects: Objects, grade: Graded, unit: Final, job: Job | None, uploaded: object) -> None:
    """Record why a unit of a live grade ended with no stored verdict; one with a verdict keeps its report instead."""
    if grade.superseded or (job is not None and uploaded is not None and unit.outcome not in UNSTORED):
        return
    record: dict[str, Any] = {"run": grade.run, "kind": unit.kind, "key": unit.key, "outcome": unit.outcome}
    if job is None:
        record["reason"] = GONE
    else:
        record |= {
            "job": job.id,
            "head": job.head,
            "attempts": job.attempts,
            "worker": job.worker,
            "report_uploaded": uploaded is not None,
            "lease_history": list(job.lease_history),
        }
    _replace(objects, f"{_records(grade.run)}{unit.key}.json", json.dumps(record, indent=2).encode())


def _line(unit: Final, path: str, base: str) -> str:
    state = f"lost ({unit.outcome})" if unit.outcome in UNGRADED else "failed"
    link = f"[report]({base}/{path})" if base else f"`{path}`"
    return f"- {state} {unit.kind} `{unit.key}`: {link}\n"


def report(objects: Objects, grade: Graded, check: str, units: Sequence[Final], base: str) -> UnitReport | None:
    """Return the counts of a completed check's units and a line per failed or lost one, failed first, storing the
    lines as the check's page when there are any; None for a superseded grade and a check of no unit."""
    if grade.superseded or not units:
        return None
    run = grade.run
    lost = [unit for unit in units if unit.outcome in UNGRADED]
    failed = [unit for unit in units if unit.outcome != PASSED and unit.outcome not in UNGRADED]
    passed = len(units) - len(lost) - len(failed)
    counts = f"Units: {len(failed)} failed, {len(lost)} lost, {passed} passed"
    if not (failed or lost):
        return UnitReport(counts, (), "")
    kept = set(objects.keys(_records(run)))
    lines: list[str] = []
    for unit in [*failed, *lost]:
        record = f"{_records(run)}{unit.key}.json"
        lines.append(_line(unit, record if record in kept else unit_path(unit.kind, unit.key, "report"), base))
    page = f"{grade_prefix(run)}checks/{re.sub('[^a-z0-9]+', '-', check.lower()).strip('-')}.txt"
    _replace(objects, page, f"Run: {run}\n{counts}\n{''.join(lines)}".encode())
    return UnitReport(counts, tuple(lines), f"{base}/{page}" if base else page)


def read(objects: Objects, path: str) -> bytes | None:
    """Return a served object with secret patterns redacted, or None for any other path and for one not stored."""
    if not SERVED.fullmatch(path) or not objects.exists(path):
        return None
    return redact(objects.read(path).decode(errors="replace"), mode="strict").encode()
