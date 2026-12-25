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


def _fields(row: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: row[name] for name in names if name in row}


def _agent(row: dict[str, Any]) -> dict[str, Any]:
    projected = _fields(
        row,
        (
            "name",
            "seat",
            "task",
            "lane",
            "state",
            "idle_ticks",
            "input_ticks",
            "input_prompt",
            "tool_quiet_minutes",
            "pane_state",
            "started_at",
            "desired_route_kind",
            "route_kind",
            "quiet_minutes",
            "last_nudge_minutes",
        ),
    )
    if "remote_control_failure" in row:
        failed = row["remote_control_failure"]
        projected["remote_control_failure"] = _fields(failed, ("at", "message")) if failed else failed
    if "profile_decision" in row:
        decision = row["profile_decision"]
        if decision:
            validation: dict[str, Any] = decision.get("validation") or {}
            decision = _fields(decision, ("master_placement",))
            if decision.get("master_placement"):
                decision["master_placement"] = _fields(decision["master_placement"], ("headless", "hive"))
            if validation.get("missing_skills"):
                decision["validation"] = _fields(validation, ("profile", "missing_skills"))
        projected["profile_decision"] = decision
    return projected


def compact(snapshot: Snapshot) -> Snapshot:
    ledger = snapshot.ledger
    tasks = [
        {**_fields(task, ("id", "title", "state", "claimed_by", "gain", "phase")), "pr_url": health.has_outcome(task)}
        for task in ledger["tasks"]
    ]
    events = [
        _fields(event, ("kind", "by", "target", "at", "head", "after", "error", "text"))
        for event in ledger["_meta"]["events"]
    ]
    return Snapshot(
        {"tasks": tasks, "_meta": {"events": events}, "review_rounds": ledger.get("review_rounds", {})},
        [_agent(row) for row in snapshot.rows],
        {name: _fields(counts, ("since", "watch", "act")) for name, counts in snapshot.activity.items()},
        snapshot.limits,
        snapshot.waiting,
        snapshot.green,
        snapshot.talk,
        snapshot.detected,
    )
