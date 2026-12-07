"""The CPU part of swarm health findings: the health calculator and row attachment over one plain snapshot.

The parent gathers every store, Redis, file and environment read into the snapshot; this module reads nothing else,
so it runs the same in the tick's CPU worker child as in the caller's process.
"""

from dataclasses import dataclass
from typing import Any

from scripts.swarm.health import findings as health
from scripts.swarm.health import rows as finding_rows
from scripts.swarm.health.findings import Finding, Limits


@dataclass(frozen=True)
class Snapshot:
    """Every input the health computation reads, gathered by the parent before the call."""

    ledger: dict[str, Any]
    rows: list[dict[str, Any]]
    activity: dict[str, Any]
    limits: Limits
    waiting: frozenset[str]
    green: frozenset[str]
    talk: dict[str, int] | None
    detected: list[Finding]


def compute(snapshot: Snapshot) -> list[Finding]:
    """Return the health calculator's findings followed by the detected ones, each with the ledger rows behind it."""
    ledger = snapshot.ledger
    calculated: list[Finding] = health.findings(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        ledger,
        snapshot.rows,
        snapshot.activity,
        snapshot.limits,
        snapshot.waiting,
        snapshot.green,
        snapshot.talk,
    )
    found = calculated + snapshot.detected
    tasks = {task["id"]: task for task in ledger["tasks"]}
    return finding_rows.attach(found, ledger["_meta"]["events"], tasks, snapshot.rows)
