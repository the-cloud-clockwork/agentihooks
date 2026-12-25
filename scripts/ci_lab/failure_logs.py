"""What a gate's check run shows of its failed units: the log tail of each, or why a failed unit shows none."""

from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Protocol

from hooks.secrets import redact
from scripts.ci_lab import expand_tests
from scripts.ci_lab.checks import LOG_TAIL, LOGS_LIMIT
from scripts.ci_lab.objects import Objects, unit_path
from scripts.ci_lab.outcomes import FAILED, UNSERVED
from scripts.ci_lab.units import Unit

__all__ = ["collect"]

KINDS = ("static", expand_tests.KIND)
NAMED = 10


class Slot(Protocol):
    """The part of a grade's unit a failure report reads."""

    kind: str
    key: str
    members: list[str]
    outcome: str


def collect(objects: Objects, slots: Sequence[Slot]) -> tuple[tuple[tuple[Unit, str], ...], str]:
    """Return the log tail of each failed static or test unit, secret patterns redacted before the cut, and the line
    the check's summary adds for those that show none. Once the tails fill the share of a check run's text logs may
    take, a later unit's log is not read and its tail is empty, so it counts among the ones render leaves out."""
    logs: list[tuple[Unit, str]] = []
    silent: list[str] = []
    shown = 0
    for slot in slots:
        if slot.kind not in KINDS or slot.outcome not in (FAILED, UNSERVED):
            continue
        tail, reason = ("", "") if shown >= LOGS_LIMIT else _tail(objects, slot)
        if reason:
            silent.append(f"{slot.kind} `{slot.key}` ({reason})")
            continue
        shown += len(tail)
        logs.append((Unit(slot.kind, slot.key, tuple(slot.members)), tail))
    return tuple(logs), _silent(silent)


def _tail(objects: Objects, slot: Slot) -> tuple[str, str]:
    """Return the redacted tail of a failed unit's stored log and no reason, or no tail and the reason."""
    if slot.outcome == UNSERVED:
        return "", "it never ran, the remote no longer serves its commit"
    path = unit_path(slot.kind, slot.key, "log")
    if path not in objects.keys(str(PurePosixPath(path).parent) + "/"):
        return "", "no log is stored for it"
    log = objects.read(path)
    if not log:
        return "", "its stored log is empty"
    return redact(log.decode(errors="replace"), mode="strict")[-LOG_TAIL:], ""


def _silent(units: Sequence[str]) -> str:
    """Return the summary line naming the first NAMED failed units that show no log, empty when every one does."""
    if not units:
        return ""
    rest = f" and {len(units) - NAMED} more" if len(units) > NAMED else ""
    return f"\n{len(units)} failed units show no log: {', '.join(units[:NAMED])}{rest}."
