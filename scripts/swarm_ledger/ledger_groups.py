"""The task groups the ledger still stores, which it only releases: a lead lists `group_members` and each member
carries `merged_into`. A tick of an earlier release still sends task_group, and the ledger refuses it."""

import re
from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.op_context import OpContext

OPS = ("task_group", "task_ungroup")
REFUSED_LANES = ("eng", "ci", "plan", "expert")
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")
ITEM_RE = re.compile(r"^tasks/[^/]+$")


def check(op: dict[str, Any]) -> None:
    if op["op"] == "task_group":
        return
    by = op.get("by")
    if not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator":
        raise ValueError(f"{op['op']} needs `by`, an agent name other than operator")
    if set(op) - {"if_match"} != {"op", "id", "by", "item"} or not ITEM_RE.match(str(op["item"])):
        raise ValueError("task_ungroup takes only an id, by, an item tasks/<lead id> and an if_match")
    expected = op.get("if_match", {"group_members": []})
    members = expected.get("group_members") if isinstance(expected, dict) else None
    if not isinstance(members, list) or set(expected) != {"group_members"} or not _task_ids(members):
        raise ValueError("task_ungroup if_match holds only group_members, a list of task ids")


def _task_ids(members: list[Any]) -> bool:
    """Whether every member is a task id."""
    return all(isinstance(m, str) and ID_RE.match(m) for m in members)


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    if op["op"] == "task_group":
        ctx.refused.append("task_group refused: the ledger groups no tasks")
        return False
    lane = ports.swarm().naming.lane_of(op["by"])
    if lane in REFUSED_LANES:
        ctx.refused.append(f"{op['by']} works in the {lane} lane and cannot release a task group")
        return False
    known: dict[str, dict[str, Any]] = {t["id"]: t for t in doc["tasks"]}
    lead_id = op["item"].split("/")[1]
    if not known.get(lead_id, {}).get("group_members"):
        ctx.refused.append(f"{op['item']} leads no group")
        return False
    if "if_match" in op and known[lead_id]["group_members"] != op["if_match"]["group_members"]:
        ctx.refused.append(f"{op['item']} changed its group members")
        return False
    released = [m for m in known[lead_id].pop("group_members") if known.get(m, {}).get("merged_into") == lead_id]
    ctx.stamp(f"{op['item']}/group_members", op["by"])
    for member in released:
        del known[member]["merged_into"]
        ctx.stamp(f"tasks/{member}/merged_into", op["by"])
    ctx.record(op["by"], "ungrouped", op["item"], text=", ".join(released))
    return True
