"""The numbered swarm lane of a task or a phase, apart from the role lane in the task field `lane`."""

import re
import sys
from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.op_context import OpContext

FIELD = "swarm_lane"
LANES = (1, 2, 3)
DEFAULT = 1
OPERATOR = "operator"
MASTER = "master"
REVIEW = "review"
OPS = ("swarm_lane_set",)
NOUNS = {"tasks": "task", "phases": "phase"}
ITEM_RE = re.compile(r"^(tasks|phases)/([^/]+)$")
REVIEWED_RE = re.compile(r" Author task (\S+)\.$")
OUTSIDE = "swarm_lane must be 1, 2 or 3"
SHAPE = "swarm_lane_set takes an id, an item tasks/<id> or phases/<id>, a lane and an optional author by"


def check(op: dict[str, Any]) -> None:
    by = op.get("by", OPERATOR)
    shape = set(op) - {"by"} == {"op", "id", "item", "lane"} and isinstance(by, str) and bool(by)
    if not shape or not ITEM_RE.match(str(op["item"])):
        raise ValueError(SHAPE)
    check_fields({FIELD: op["lane"]})


def check_fields(fields: dict[str, Any]) -> None:
    if FIELD in fields and (type(fields[FIELD]) is not int or fields[FIELD] not in LANES):
        raise ValueError(OUTSIDE)


def from_text(fields: dict[str, Any]) -> dict[str, Any]:
    if FIELD not in fields:
        return fields
    if fields[FIELD] not in map(str, LANES):
        sys.exit(OUTSIDE)
    return {**fields, FIELD: int(fields[FIELD])}


def refusal(by: str, noun: str) -> str:
    from scripts.swarm_ledger.ledger_tasks import PROPOSE

    if by == OPERATOR or ports.swarm().naming.lane_of(by) == MASTER:
        return ""
    return f"{by} cannot set a {noun} swarm lane: {PROPOSE}"


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    [(name, item_id)] = ITEM_RE.findall(op["item"])
    row = _row(doc, name, item_id)
    if row is None:
        return False
    by, lane = op.get("by", OPERATOR), op["lane"]
    if refused := refusal(by, NOUNS[name]):
        ctx.refused.append(refused)
        return False
    if row.get(FIELD) != lane:
        row[FIELD] = lane
        note(op["item"], lane, by, ctx)
    return True


def note(item: str, lane: int, by: str, ctx: OpContext) -> None:
    ctx.stamp(f"{item}/{FIELD}", by)
    ctx.record(by, "swarm lane set", item, text=str(lane))


def effective(task: dict[str, Any], doc: dict[str, Any]) -> int:
    """The lane of a task: its own value, else that of the task it reviews, else its phase's, else 1."""
    source = _reviewed(task, doc) or task
    phase = _row(doc, "phases", source.get("phase", "")) or {}
    return task.get(FIELD) or source.get(FIELD) or phase.get(FIELD) or DEFAULT


def _reviewed(task: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any] | None:
    named = REVIEWED_RE.search(task.get("description", "")) if task.get("kind") == REVIEW else None
    return _row(doc, "tasks", named[1]) if named else None


def _row(doc: dict[str, Any], name: str, item_id: str) -> dict[str, Any] | None:
    rows: list[dict[str, Any]] = doc.get(name) or []
    return next((row for row in rows if row["id"] == item_id), None)
