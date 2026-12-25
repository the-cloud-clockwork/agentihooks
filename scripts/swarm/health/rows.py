"""Health finding rows: the ledger events behind each finding, the agent's last outcome, and which rows were required.

A row is required by doctrine when it is a task state change the engineer loop must record, and by the task when it
is the agent's own comment on its claimed task or that task's phase, which the task prompt asks for as work lands.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from scripts.swarm.health.findings import HELD, NOT_TRANSITIONS, Finding, has_outcome, target_task

ROW_LIMIT = 20
TEXT_LIMIT = 60
DOCTRINE = frozenset({"task claimed", "task pr", "task parked", "task unparked", "task blocked", "task done"})


def attach(
    found: list[Finding], events: list[dict[str, Any]], tasks: dict[str, dict[str, Any]], agents: list[dict[str, Any]]
) -> list[Finding]:
    """Each finding with the ledger rows behind its subject, newest last, and its agent's last outcome."""
    seats = {agent["seat"]: agent["name"] for agent in agents if agent.get("seat")}
    rows = list(events)
    about, by = _grouped(rows, "target"), _grouped(rows, "by")
    return [_with_rows(finding, about, by, tasks, seats.get(finding.subject, finding.subject)) for finding in found]


def _grouped(events: list[dict[str, Any]], field: str) -> dict[Any, list[dict[str, Any]]]:
    """The events by their ``field``, each group in the order given."""
    groups: dict[Any, list[dict[str, Any]]] = {}
    for event in events:
        groups.setdefault(event.get(field), []).append(event)
    return groups


def _at(event: dict[str, Any]) -> int:
    return event.get("at") or 0


def _with_rows(
    finding: Finding,
    about: dict[Any, list[dict[str, Any]]],
    by: dict[Any, list[dict[str, Any]]],
    tasks: dict[str, dict[str, Any]],
    seated: str,
) -> Finding:
    if finding.subject in tasks:
        actor = tasks[finding.subject].get("claimed_by")
        mine = about.get(f"tasks/{finding.subject}", [])
    else:
        actor = seated
        mine = by.get(actor, [])
    if finding.kind == "ceremony":
        mine = [e for e in mine if e.get("kind") not in NOT_TRANSITIONS]
    mine = sorted(mine, key=_at)
    owned = _owned(tasks, actor)
    rows = tuple(_row(e, tasks, owned) for e in mine[-ROW_LIMIT:])
    return replace(
        finding, rows=rows, rows_total=len(mine), last_outcome=_last_outcome(by.get(actor, []), tasks, actor)
    )


def _owned(tasks: dict[str, dict[str, Any]], actor: str | None) -> set[tuple[str, str]]:
    held = [task for task in tasks.values() if actor and task.get("claimed_by") == actor and task.get("state") in HELD]
    targets = {f"tasks/{task['id']}" for task in held} | {
        f"phases/{task['phase']}" for task in held if task.get("phase")
    }
    return {(str(actor), target) for target in targets}


def _row(event: dict[str, Any], tasks: dict[str, dict[str, Any]], owned: set[tuple[str, str]]) -> dict[str, Any]:
    kind, target = event.get("kind", ""), event.get("target", "")
    required = ""
    if kind in DOCTRINE:
        required = "doctrine"
    elif kind == "comment added" and (event.get("by"), target) in owned:
        required = "task"
    label = " ".join(_label(event, tasks).split())
    return {
        "at": _at(event),
        "kind": kind,
        "target": target,
        "text": label[:TEXT_LIMIT],
        "required": required,
    }


def _label(event: dict[str, Any], tasks: dict[str, dict[str, Any]]) -> str:
    if event.get("text"):
        return str(event["text"])
    if event.get("after"):
        return f"after {event['after']}"
    tid = target_task(event.get("target"))
    return (tasks.get(tid, {}).get("title") or "") if tid else str(event.get("error") or "")


def _last_outcome(mine: list[dict[str, Any]], tasks: dict[str, dict[str, Any]], actor: str | None) -> str:
    done = [
        e
        for e in mine
        if actor and e.get("kind") == "task done" and has_outcome(tasks.get(target_task(e.get("target")), {}))
    ]
    if not done:
        return "none recorded"
    last = max(done, key=_at)
    tid = target_task(last["target"])
    return f"{tasks[tid].get('title') or tid} at {_stamp(_at(last))}"


def _stamp(at_ms: int) -> str:
    return datetime.fromtimestamp(at_ms / 1000, UTC).strftime("%Y-%m-%d %H:%M")
