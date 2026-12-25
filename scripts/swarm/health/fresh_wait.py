"""Landed fixes that wait too long for a fresh session to show their check passing, a health finding for the master.

The limits come from 153 direct landings measured on 25 December 2026: a receipt came at most 368 minutes after the
first running build that held the landing in 95 of 100, and that build ran at most 1431 minutes after the landing."""

from typing import Any

from scripts.swarm import fresh_proof
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.store import RedisStore

KIND = "fresh check overdue"
HELD_MS = 8 * 60 * MINUTE_MS
UNHELD_MS = 24 * 60 * MINUTE_MS
HELD = "eight hours after the first running build that holds the landing"
UNHELD = "one day with no running build that holds the landing"


def _answer(receipt: dict[str, Any]) -> str:
    if reason := receipt.get("cannot_tell"):
        return f"the last session that ran the check could not tell: {reason}"
    return "the check failed in the last session that ran it" if receipt else ""


def _finding(
    task: dict[str, Any], build: dict[str, Any], receipt: dict[str, Any], began: int, now_ms: int
) -> Finding | None:
    """The finding on one waiting task, None once its check passed, while it is in time or when nothing says when its
    wait began."""
    live: int = build.get("published_ms", 0)
    start, limit = (live, HELD_MS) if live else (began, UNHELD_MS)
    if receipt.get("passed") or not start or now_ms - start <= limit:
        return None
    landed, minutes = task.get("pr_url") or "", (now_ms - (began or start)) // MINUTE_MS
    name = task.get(fresh_proof.FIELD)
    check = f" {name}" if name else ", which is not named"
    says = f"task {task['id']} has waited {minutes} minutes for a fresh session to show its check{check}"
    evidence, answer = [f"landing {landed or 'not named'}"], _answer(receipt)
    if live:
        says += f": a build that holds its landing has run for {(now_ms - live) // MINUTE_MS} minutes"
        evidence.append(f"build {build['revision'][:9]} of {build['repo']}")
        evidence.append(answer or "no session ran the check on a build that holds it")
    else:
        says += ": no running build that holds its landing was seen yet, and before that no session can prove it"
    return Finding(
        KIND,
        f"tasks/{task['id']}",
        says,
        tuple(evidence),
        HELD if live else UNHELD,
        minutes,
        evidence_identity=(landed, live, answer),
    )


def findings(
    store: RedisStore, slug: str, tasks: list[dict[str, Any]], stamps: dict[str, dict[str, Any]], now_ms: int
) -> list[Finding]:
    """One finding for each task not done whose landing waits past its limit; ``stamps`` say when each wait began."""
    waiting = [
        task
        for task in tasks
        if task.get("awaiting") == fresh_proof.FRESH and task.get("state") != "done" and not task.get("out_of_scope")
    ]
    client: Any = store
    known = fresh_proof.waits(client.redis, slug, waiting) if waiting else {}
    judged = (
        _finding(task, *known[task["id"]], stamps.get(f"tasks/{task['id']}/awaiting", {}).get("at") or 0, now_ms)
        for task in waiting
    )
    return [found for found in judged if found is not None]
