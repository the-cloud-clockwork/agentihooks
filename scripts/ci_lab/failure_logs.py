"""The stored logs a gate's check run shows of its failed units, why a failed unit shows none, and the log of each unit
the lab lost.

`read` takes the failed static and test units in order and stops once the tails read fill the share of a check run's
text kept for logs, or once it looked at READS units, so a gate that failed hundreds of units costs a scheduler pass a
bounded number of object reads.
"""

from collections.abc import Sequence
from typing import Protocol

from hooks.secrets import redact
from scripts.ci_lab import unit_reports
from scripts.ci_lab.checks import LOG_TAIL, LOGS_LIMIT
from scripts.ci_lab.objects import Objects, unit_path
from scripts.ci_lab.outcomes import FAILED, LOSSES, UNSERVED, key_list
from scripts.ci_lab.units import Unit

__all__ = ["READS", "read"]

KINDS = frozenset({"static", "test"})
READS = 50
UNSTORED_LOG = "none is stored: the worker uploaded none or it expired"
EMPTY_LOG = "the stored log is empty"
NO_COMMIT = "GitHub no longer served their commit"


class Final(Protocol):
    """A unit of a grade with its outcome."""

    kind: str
    key: str
    members: list[str]
    outcome: str


def read(objects: Objects, run: str, units: Sequence[Final]) -> tuple[tuple[tuple[Unit, str], ...], str]:
    """Return each failed static or test unit with its stored log, then each unit the run lost with the log of its
    loss, secret patterns redacted, and the lines a check summary adds: the failed units that show no log under each
    reason, and how many logs were not read."""
    failed = [unit for unit in units if unit.kind in KINDS and unit.outcome == FAILED]
    unserved = [unit.key for unit in units if unit.kind in KINDS and unit.outcome == UNSERVED]
    logs: list[tuple[Unit, str]] = []
    missing: dict[str, list[str]] = {UNSTORED_LOG: [], EMPTY_LOG: [], NO_COMMIT: unserved}
    seen = filled = 0
    for unit in failed[:READS]:
        if filled >= LOGS_LIMIT:
            break
        seen += 1
        path = unit_path(unit.kind, unit.key, "log")
        if not objects.exists(path):
            missing[UNSTORED_LOG].append(unit.key)
        elif not (log := objects.read(path)):
            missing[EMPTY_LOG].append(unit.key)
        else:
            text = redact(log.decode(errors="replace"), mode="strict")
            logs.append((Unit(unit.kind, unit.key, tuple(unit.members)), text))
            filled += min(len(text), LOG_TAIL)
    lines = [
        f"\n{len(keys)} failed units show no log here, because {reason}: {key_list(keys)}."
        for reason, keys in missing.items()
        if keys
    ]
    if left := len(failed) - seen:
        lines.append(f"\nThe logs of {left} more failed units were not read for this check.")
    logs += _losses(objects, run, units, READS - seen, LOGS_LIMIT - filled)
    return tuple(logs), "".join(lines)


def _losses(objects: Objects, run: str, units: Sequence[Final], reads: int, room: int) -> list[tuple[Unit, str]]:
    """Return the units the run lost with the log of each loss, reading at most reads records and none once the room
    is filled."""
    logs: list[tuple[Unit, str]] = []
    lost = [unit for unit in units if unit.outcome in LOSSES]
    for unit in lost[:reads]:
        if room <= 0:
            break
        if text := unit_reports.loss(objects, run, unit.key):
            logs.append((Unit(unit.kind, unit.key, tuple(unit.members)), text))
            room -= min(len(text), LOG_TAIL)
    return logs
