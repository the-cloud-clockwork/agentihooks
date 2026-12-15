"""Consultation receipts: the task context delivery binds a receipt to its task's current revision, and check names why
a receipt no longer matches, so the next brain refresh redelivers the pack."""

import hashlib
import json

PURPOSE = "task"
SPEC = ("title", "description", "plan_slice", "plan_lines", "phase")
DELIVERED, EMPTY, FAILED = "delivered", "empty", "failed"
CONSULTED = frozenset({DELIVERED, EMPTY})
NO_RECEIPT = "no task context was delivered to this session"
UNRELATED = "the receipt answers another purpose than this task"
OTHER_TASK = "the receipt belongs to another task"
STALE_GENERATION = "the receipt predates the current claim of this task"
STALE_REVISION = "the task spec changed after the receipt"
OTHER_BRAIN = "the receipt came from another brain"
EXPIRED = "the receipt expired"
FAILED_RESULT = "the brain failed to answer, so nothing was consulted"


def task_row(ledger_dir, slug, task):
    from scripts.swarm_ledger.storage import read_ledger

    doc = read_ledger(ledger_dir, slug, f"tasks/{task}") or {}
    return next((t for t in doc.get("tasks", []) if t.get("id") == task), {})


def bind(task, row, brain):
    spec = json.dumps({name: row.get(name, "") for name in SPEC}, sort_keys=True)
    return {
        "purpose": PURPOSE,
        "task": task,
        "revision": hashlib.sha256(spec.encode()).hexdigest(),
        "generation": row.get("claim_generation", 0),
        "brain": brain,
    }


def check(receipt, current, now):
    if not receipt:
        return NO_RECEIPT
    if receipt.get("purpose") != PURPOSE:
        return UNRELATED
    if receipt.get("task") != current["task"]:
        return OTHER_TASK
    if receipt.get("generation") != current["generation"]:
        return STALE_GENERATION
    if receipt.get("revision") != current["revision"]:
        return STALE_REVISION
    if receipt.get("brain") != current["brain"]:
        return OTHER_BRAIN
    if receipt.get("expires", 0) <= now:
        return EXPIRED
    return "" if receipt.get("result") in CONSULTED else FAILED_RESULT
