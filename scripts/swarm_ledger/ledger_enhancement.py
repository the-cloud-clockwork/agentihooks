import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.op_context import OpContext

OPS = ("task_enhancement", "task_grade")
WITHDRAWN = "enhancement_withdrawn"
SENDER = "swarm"
OPERATOR = "operator"
VALUES = ("", "needed", "planned", "skipped")
WORKER_LANES = ("eng", "ci")
KEYS = {"op", "id", "by", "item", "enhancement"}
ITEM_RE = re.compile(r"^tasks/[^/]+$")
SHAPE = f"task_enhancement takes an id, an author by, an item tasks/<id> and an enhancement, one of {VALUES}"
UNKNOWN = "task {task} is not on this ledger"
SKIP = "{by} cannot skip the enhancement of task {task}: only the master or the operator skips it"
WORKER = "{by} works in the {lane} lane and cannot set the enhancement of task {task}"
PLANNED = (
    "{by} cannot mark the enhancement of task {task} planned: its closed enhancement plan task, the master or the "
    "operator does"
)


def check(op: dict[str, Any]) -> None:
    if op["op"] == "task_grade":
        if set(op) != KEYS - {"enhancement"} or not ITEM_RE.match(str(op["item"])) or not isinstance(op["by"], str):
            raise ValueError(SHAPE)
        return
    shaped = set(op) - {"expected", "release"} == KEYS and ITEM_RE.match(str(op["item"])) is not None
    if not (
        shaped
        and isinstance(op["by"], str)
        and op["by"]
        and op["enhancement"] in VALUES
        and op.get("expected") in (None, *VALUES)
    ):
        raise ValueError(SHAPE)
    if "release" in op:
        if op["enhancement"] != "skipped" or not isinstance(op["release"], list):
            raise ValueError(SHAPE)
        rows: list[dict[str, Any]] = op["release"]  # pyright: ignore[reportUnknownVariableType]
        if any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in rows):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError(SHAPE)


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    task_id = op["item"].split("/")[1]
    task = next((t for t in doc["tasks"] if t["id"] == task_id), None)
    if op["op"] == "task_grade":
        if (
            task is None
            or op["by"] not in (SENDER, OPERATOR)
            and ports.swarm().naming.lane_of(op["by"])
            not in (
                "master",
                "slave",
            )
        ):
            return False
        refusals = len(ctx.refused)
        grade(doc, task, ctx)
        return len(ctx.refused) == refusals
    refusal = UNKNOWN.format(task=task_id) if task is None else refused(doc, op, task_id)
    if task is None or refusal:
        ctx.refused.append(refusal)
        return False
    if "expected" in op and task.get("enhancement") != op["expected"]:
        ctx.refused.append(f"task {task_id} enhancement changed")
        return False
    deciding = op["by"] == OPERATOR or ports.swarm().naming.lane_of(op["by"]) in ("master", "slave")
    if (
        op["enhancement"] == "planned"
        and not deciding
        and (
            task.get("enhancement") != "needed"
            or ports.swarm().claim_hold.settled({"enhances": task_id}, {task_id: task})
            or frozen(doc, task)
        )
    ):
        ctx.refused.append(f"task {task_id} no longer accepts enhancement completion")
        return False
    if "release" in op and not release(doc, task, op, ctx):
        return False
    if op["by"] == SENDER and "expected" in op and op["enhancement"] == "needed":
        if frozen(doc, task) or not ports.swarm().claim_hold.grading(task):
            ctx.refused.append(f"task {task_id} no longer needs unfrozen grading")
            return False
    task["enhancement"] = op["enhancement"]
    ctx.stamp(f"{op['item']}/enhancement", op["by"])
    ctx.record(op["by"], "enhancement set", op["item"], text=op["enhancement"])
    return True


def refused(doc: dict[str, Any], op: dict[str, Any], task_id: str) -> str:
    by, value = op["by"], op["enhancement"]
    lane = ports.swarm().naming.lane_of(by)
    deciding = by == OPERATOR or lane in ("master", "slave")
    if value == "skipped" and not deciding:
        return SKIP.format(by=by, task=task_id)
    if lane in WORKER_LANES:
        return WORKER.format(by=by, lane=lane, task=task_id)
    if value == "planned" and not (deciding or closed_by(doc, task_id, by)):
        return PLANNED.format(by=by, task=task_id)
    return ""


def closed_by(doc: dict[str, Any], task_id: str, by: str) -> bool:
    return any(
        (task.get("enhances"), task.get("claimed_by"), task.get("state")) == (task_id, by, "done")
        and not task.get("out_of_scope")
        for task in doc["tasks"]
    )


def frozen(doc: dict[str, Any], task: dict[str, Any]) -> bool:
    from scripts.swarm_ledger.repository import hierarchy
    from scripts.swarm_ledger.repository.live_rows import ancestry

    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return bool(ports.swarm().freeze.frozen(task, doc.get("freezes") or [], ancestry(task, graph)))


@dataclass(frozen=True)
class FreezeIndex:
    """The freeze rows as verb and target pairs and every task's ancestry, as a write found them before it changed its
    rows. A freeze write changes no task and no hierarchy link, so the ancestry still holds after it."""

    rows: frozenset[tuple[str, str]]
    chains: dict[str, list[str]]


def freeze_index(doc: dict[str, Any]) -> FreezeIndex:
    from scripts.swarm_ledger.repository import hierarchy
    from scripts.swarm_ledger.repository.live_rows import ancestry

    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    records: list[dict[str, Any]] = doc.get("freezes") or []
    rows = frozenset((row["verb"], row["target"]) for row in records)
    return FreezeIndex(rows, {task["id"]: ancestry(task, graph) for task in doc.get("tasks", [])})


def thawed(doc: dict[str, Any], found: FreezeIndex) -> set[str]:
    """The tasks the write thawed. A task's frozen state reads only its own fields, its ancestry and the verb and
    target pairs, so only a task covered by a target the write added or removed is checked against both row sets."""
    from scripts.swarm_ledger.repository.live_rows import covers

    rows: list[dict[str, Any]] = doc.get("freezes") or []
    changed = {target for _, target in found.rows ^ {(row["verb"], row["target"]) for row in rows}}
    moved = [
        task
        for task in doc.get("tasks", [])
        if any(covers(target, task, found.chains[task["id"]]) for target in changed)
    ]
    frozen = ports.swarm().freeze.frozen
    before = [{"verb": verb, "target": target} for verb, target in found.rows]
    was = {task["id"] for task in moved if frozen(task, before, found.chains[task["id"]])}
    return was - {task["id"] for task in moved if frozen(task, rows, found.chains[task["id"]])}


def withdraw(plan: dict[str, Any], ctx: OpContext) -> None:
    if not withdrawable(plan):
        return
    plan["out_of_scope"] = True
    plan[WITHDRAWN] = True
    ctx.stamp(f"tasks/{plan['id']}/out_of_scope", SENDER)
    ctx.record(
        SENDER,
        "enhancement withdrawn",
        f"tasks/{plan['id']}",
        recipient=plan.get("claimed_by") or "",
        target_task=plan["enhances"],
    )


def withdrawable(plan: dict[str, Any]) -> bool:
    return not (plan.get("done") or plan.get("state") == "done" or plan.get("out_of_scope"))


def reconcile(doc: dict[str, Any], found: FreezeIndex, ctx: OpContext, save: Callable[[], None]) -> None:
    """Withdraw planning for frozen work and grade thawed work, calling save before the first change in place."""
    released = thawed(doc, found)
    rows: list[dict[str, Any]] = doc.get("freezes") or []
    tasks: dict[str, dict[str, Any]] = {task["id"]: task for task in doc.get("tasks", [])}
    frozen = ports.swarm().freeze.frozen
    for plan in doc.get("tasks", []):
        target = tasks.get(plan.get("enhances"))
        if target is not None and withdrawable(plan) and frozen(target, rows, found.chains[target["id"]]):
            save()
            withdraw(plan, ctx)
    for task in list(doc.get("tasks", [])):
        if task["id"] in released and (problems := ports.swarm().claim_hold.grading(task)):
            save()
            mark(doc, task, problems, ctx)


def grade(doc: dict[str, Any], task: dict[str, Any], ctx: OpContext) -> bool:
    if frozen(doc, task):
        for plan in doc.get("tasks", []):
            if plan.get("enhances") == task["id"]:
                withdraw(plan, ctx)
        return True
    return mark(doc, task, ports.swarm().claim_hold.grading(task), ctx)


def mark(doc: dict[str, Any], task: dict[str, Any], problems: list[str], ctx: OpContext) -> bool:
    if not problems:
        return False
    if not planning(doc, task, problems, ctx):
        return True
    task["enhancement"] = "needed"
    ctx.stamp(f"tasks/{task['id']}/enhancement", SENDER)
    ctx.record(SENDER, "enhancement set", f"tasks/{task['id']}", text="needed")
    return True


def planning(doc: dict[str, Any], task: dict[str, Any], problems: list[str], ctx: OpContext) -> bool:
    from scripts.swarm_ledger import ledger_core

    tid = task["id"]
    plan_id = f"enhance-{tid}"
    plan = next((row for row in doc["tasks"] if row["id"] == plan_id), None)
    if plan is not None:
        if plan.get("enhances") != tid:
            ctx.refused.append(f"enhancement identity for task {tid} is already used")
            return False
        if plan.get(WITHDRAWN):
            plan.pop(WITHDRAWN)
            plan.update(
                out_of_scope=False,
                state="open",
                claimed_by="",
                claim_generation=int(plan.get("claim_generation") or 0) + 1,
            )
            ctx.stamp(f"tasks/{plan_id}/out_of_scope", SENDER)
            ctx.record(SENDER, "enhancement resumed", f"tasks/{plan_id}")
        return True
    phase = task.get("phase") or plan_id
    operations: list[dict[str, Any]] = []
    if not task.get("phase"):
        operations = [
            {
                "op": "phase_add",
                "id": f"thin-phase-{tid}",
                "by": SENDER,
                "phase": phase,
                "title": "Plan the thin task",
                "planning": "manual",
                "not_duplicate": "A separate thin task needs planning.",
            },
            {
                "op": "task_update",
                "id": f"thin-move-{tid}",
                "by": SENDER,
                "item": f"tasks/{tid}",
                "fields": {"phase": phase},
            },
        ]
    operations.append(
        {
            "op": "task_add",
            "id": f"thin-add-{tid}",
            "by": SENDER,
            "task": plan_id,
            "title": "Plan the thin task",
            "lane": "plan",
            "kind": "plan",
            "phase": phase,
            "description": " ".join(
                [
                    "Write a full plan section before an engineer claims this task.",
                    *problems,
                    "Its current description:",
                    task.get("description") or "none.",
                ]
            ),
            "enhances": tid,
            "not_duplicate": "A separate thin task needs planning.",
        }
    )
    for operation in operations:
        ledger_core.check_op(operation)  # pyright: ignore[reportUnknownMemberType]
        if not ledger_core.apply_op(doc, operation, ctx):
            return False
    return True


def assigning(task: dict[str, Any], fields: dict[str, Any]) -> bool:
    state = fields.get("state", task.get("state"))
    return bool(
        state not in ("done", "pr", "blocked")
        and (
            state == "claimed"
            and task.get("state") != "claimed"
            or fields.get("claimed_by")
            and fields["claimed_by"] != task.get("claimed_by")
        )
    )


def assignment(doc: dict[str, Any], task: dict[str, Any], fields: dict[str, Any], ctx: OpContext) -> bool:
    if not assigning(task, fields):
        return False
    target = next((row for row in doc["tasks"] if row["id"] == task.get("enhances")), task)
    if target is not task:
        rows = {row["id"]: row for row in doc["tasks"]}
        if not ports.swarm().claim_hold.settled(task, rows) and not frozen(doc, task) and not frozen(doc, target):
            return False
        ctx.refused.append(f"task {task['id']} enhancement planning was withdrawn")
        return True
    if frozen(doc, target):
        ctx.refused.append(f"task {task['id']} is frozen")
        return True
    problems: list[str] = ports.swarm().claim_hold.grading({**task, "state": "open"})
    if mark(doc, task, problems, ctx) or ports.swarm().claim_hold.thin(task):
        ctx.refused.append(f"task {task['id']} is held for unfrozen grading")
        return True
    return False


def plan_snapshot(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": plan["id"],
        "enhances": plan.get("enhances") or "",
        "state": plan.get("state") or "open",
        "claimed_by": plan.get("claimed_by") or "",
        "claim_generation": int(plan.get("claim_generation") or 0),
        "done": bool(plan.get("done")),
        "out_of_scope": bool(plan.get("out_of_scope")),
    }


def release(doc: dict[str, Any], task: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    plans = [row for row in doc["tasks"] if row.get("enhances") == task["id"]]
    current = sorted((plan_snapshot(plan) for plan in plans), key=lambda row: row["id"])
    expected = sorted(op["release"], key=lambda row: row["id"])
    protected = task.get("state") != "open" or task.get("out_of_scope") or task.get("branch") or task.get("pr_url")
    if current != expected or protected or frozen(doc, task) or ports.swarm().claim_hold.grading(task):
        ctx.refused.append(f"task {task['id']} release records changed")
        return False
    for plan in plans:
        withdraw(plan, ctx)
    return True


def atomic(ops: list[dict[str, Any]]) -> bool:
    if len(ops) not in (2, 4):
        return False
    mark = ops[-1]
    tid = str(mark.get("item", "")).removeprefix("tasks/")
    if mark.get("op") != "task_enhancement" or mark.get("enhancement") != "needed" or "expected" not in mark:
        return False
    names = {f"thin-phase-{tid}", f"thin-move-{tid}", f"thin-add-{tid}"}
    return all(op.get("by") == SENDER for op in ops) and all(op.get("id") in names for op in ops[:-1])
