"""Grouped tasks: a lead task whose agent delivers its members' work in one pull request.

The lead lists `group_members`; each member carries `merged_into` and leaves the claim queue.
"""

import re
from copy import deepcopy
from typing import Any, cast

from scripts.swarm_ledger import ledger_kinds, ports
from scripts.swarm_ledger.op_context import OpContext

OPS = ("task_group", "task_ungroup")
MAX_TASKS = 5
MINUTES = {"S": 10, "M": 25, "L": 40}
CEILING = MINUTES["M"]
FOLD_CEILING = 2 * MINUTES["L"]
GROUPED_KINDS = ("code", "ci")
REFUSED_LANES = ("eng", "ci", "plan", "expert")
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")
ITEM_RE = re.compile(r"^tasks/[^/]+$")


def check(op: dict[str, Any]) -> None:
    by = op.get("by")
    if not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator":
        raise ValueError(f"{op['op']} needs `by`, an agent name other than operator")
    if op["op"] == "task_ungroup":
        if set(op) - {"if_match"} != {"op", "id", "by", "item"} or not ITEM_RE.match(str(op["item"])):
            raise ValueError("task_ungroup takes only an id, by, an item tasks/<lead id> and an if_match")
        expected = op.get("if_match", {"group_members": []})
        members = expected.get("group_members") if isinstance(expected, dict) else None
        if not isinstance(members, list) or set(expected) != {"group_members"} or not _task_ids(members):
            raise ValueError("task_ungroup if_match holds only group_members, a list of task ids")
        return
    if set(op) - {"if_match", "transfers"} != {"op", "id", "by", "item", "members"} or not ITEM_RE.match(
        str(op["item"])
    ):
        raise ValueError("task_group takes only an id, by, an item tasks/<lead id> and members")
    members, lead = op["members"], op["item"].split("/")[1]
    if (
        not isinstance(members, list)
        or not members
        or not all(isinstance(m, str) and ID_RE.match(m) for m in members)
        or len(set(members)) != len(members)
        or lead in members
    ):
        raise ValueError("members must list distinct task ids other than the lead")
    _check_transfer(op, lead, members)


def _task_ids(members: list[Any]) -> bool:
    """Whether every member is a task id."""
    return all(isinstance(m, str) and ID_RE.match(m) for m in members)


def _check_transfer(op: dict[str, Any], lead: str, members: list[str]) -> None:
    FENCE = ports.swarm().delivery_batching.FENCE

    if len(members) + 1 > MAX_TASKS:
        raise ValueError(f"a group holds at most {MAX_TASKS} tasks")
    if "if_match" in op:
        value = op["if_match"]
        if not isinstance(value, dict):
            raise ValueError("task_group if_match must fence every task")
        expected = cast(dict[str, Any], value)
        if not {lead, *members}.issubset(expected):
            raise ValueError("task_group if_match must fence every task")
        for match in expected.values():
            if not isinstance(match, dict) or set(cast(dict[str, Any], match)) != set(FENCE):
                raise ValueError("task_group if_match fences state, owner, claim generation and branch")
    transfers = op.get("transfers", {})
    entries: list[Any] = [*transfers.values()] if isinstance(transfers, dict) else []
    if not isinstance(transfers, dict) or not all(isinstance(t, dict) for t in entries):
        raise ValueError("task_group transfers must record owner acknowledgments and proof")


def _fence_error(group: list[dict[str, Any]], op: dict[str, Any]) -> str:
    delivery_batching = ports.swarm().delivery_batching
    delivery_relations = ports.swarm().delivery_relations

    if group[0].get("merged_into"):
        return "a grouped sibling cannot replace its delivery owner"
    if any(not delivery_relations.active(row) for row in group):
        return "only active in scope siblings can fold"
    if any(row.get("merged_into") not in (None, "", *(member["id"] for member in group)) for row in group):
        return "a sibling belongs to another delivery; refresh its owner"
    needs = any(
        row.get("state") != "open" or row.get("claimed_by") or row.get("branch") or row.get("group_members")
        for row in group
    )
    if (needs or "if_match" in op) and not delivery_batching.fenced(group, op.get("if_match", {})):
        return "task group ownership or scope changed; refresh the transfer fences"
    return ""


def _transfer_error(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, dict[str, Any]]) -> str:
    delivery_batching = ports.swarm().delivery_batching

    for member in group[1:]:
        if delivery_batching.owner(member["id"], known) == group[0]["id"]:
            continue
        if not (member.get("claimed_by") or member.get("branch")):
            continue
        transfer = op.get("transfers", {}).get(member["id"], {})
        if (
            not isinstance(transfer, dict)
            or transfer.get("owner") != member.get("claimed_by")
            or transfer.get("branch") != member.get("branch")
            or not transfer.get("proof")
        ):
            return "in flight sibling needs its current owner acknowledgment, branch and proof"
    return ""


def _scope_error(group: list[dict[str, Any]], included: list[dict[str, Any]], known: dict[str, dict[str, Any]]) -> str:
    delivery_batching = ports.swarm().delivery_batching

    compatible: list[dict[str, Any]] = [
        {**row, "state": "open", "claimed_by": "", "group_members": [], "merged_into": ""} for row in group
    ]
    if reason := refusal(compatible, known, FOLD_CEILING):
        return reason
    files = delivery_batching.intended(included)
    if files is None and len(included) > MAX_TASKS:
        return f"a group without intended files holds at most {MAX_TASKS} tasks"
    if files is not None and len(files) > (cap := delivery_batching.max_files()):
        return (
            f"task group exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of {cap} intended files;"
            " send it to the master"
        )
    return ""


def refusal(tasks: list[dict], known: dict, ceiling: int = CEILING) -> str:
    """Why these tasks cannot form one group, or '' when they can."""
    if len({(t.get("lane"), t.get("profile") or "", ledger_kinds.kind(t)) for t in tasks}) > 1:
        return "grouped tasks share the same lane, profile and kind"
    for t in tasks:
        if t["state"] != "open" or t.get("claimed_by"):
            return f"task {t['id']} is not open and unclaimed"
        if t.get("merged_into") or t.get("group_members"):
            return f"task {t['id']} is already grouped"
        if ledger_kinds.kind(t) not in GROUPED_KINDS:
            return f"task {t['id']} is not a code or ci task"
        if t.get("difficulty") not in MINUTES:
            return f"task {t['id']} needs a difficulty first"
    ids = {t["id"] for t in tasks}
    for t in tasks:
        if reached := _upstream(t, known) & ids:
            return f"task {t['id']} depends on task {sorted(reached)[0]}"
        if waiting := sorted(d for d in t.get("depends_on") or [] if known.get(d, {}).get("state") != "done"):
            return f"task {t['id']} waits on task {waiting[0]}"
    if len(tasks) > MAX_TASKS:
        return f"a group holds at most {MAX_TASKS} tasks"
    sizes = [t["difficulty"] for t in tasks]
    if any(s != "S" for s in sizes) and sum(MINUTES[s] for s in sizes) > ceiling:
        return f"together they pass {ceiling} minutes of work"
    return ""


def _upstream(task, known):
    seen = list(dict.fromkeys(task.get("depends_on") or []))
    for dep in seen:
        seen += [d for d in known.get(dep, {}).get("depends_on") or [] if d not in seen]
    return set(seen)


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    lane_of = ports.swarm().naming.lane_of

    if lane_of(op["by"]) in REFUSED_LANES:
        verb = "release" if op["op"] == "task_ungroup" else "set"
        ctx.refused.append(f"{op['by']} works in the {lane_of(op['by'])} lane and cannot {verb} a task group")
        return False
    known = {t["id"]: t for t in doc["tasks"]}
    return (_ungroup if op["op"] == "task_ungroup" else _group)(known, op, ctx)


def _group(known: dict[str, dict[str, Any]], op: dict[str, Any], ctx: OpContext) -> bool:
    delivery_batching = ports.swarm().delivery_batching

    lead_id = op["item"].split("/")[1]
    if any(task_id not in known for task_id in (lead_id, *op["members"])):
        return False
    previous = known[lead_id].get("group_members", [])
    recorded = known[lead_id].get("group_transfers", {})
    replay = (
        set(op["members"]).issubset(previous)
        and all(known[m].get("merged_into") == lead_id for m in op["members"])
        and all(recorded.get(member) == transfer for member, transfer in op.get("transfers", {}).items())
    )
    group = [known[lead_id], *(known[m] for m in op["members"])]
    included = delivery_batching.scope(group, known)
    if included is None:
        ctx.refused.append("group scope contains a missing member")
        return False
    checked = _replayed(op, lead_id) if replay else op
    if (
        reason := _fence_error(included, checked)
        or _transfer_error(included, checked, known)
        or _scope_error(group, included, known)
    ):
        ctx.refused.append(f"{op['item']} cannot lead this group: {reason}")
        return False
    if replay:
        return True
    known[lead_id]["group_members"] = list(dict.fromkeys([*previous, *op["members"]]))
    ctx.stamp(f"{op['item']}/group_members", op["by"])
    for member in op["members"]:
        known[member]["merged_into"] = lead_id
        ctx.stamp(f"tasks/{member}/merged_into", op["by"])
    if op.get("transfers"):
        known[lead_id]["group_transfers"] = {**known[lead_id].get("group_transfers", {}), **op["transfers"]}
    ctx.record(op["by"], "grouped", op["item"], text=", ".join(op["members"]))
    return True


def _replayed(op: dict[str, Any], lead_id: str) -> dict[str, Any]:
    """The op with its captured fence moved forward by the write's own effect, for judging a replay."""
    if not isinstance(op.get("if_match"), dict):
        return op
    expected = deepcopy(op["if_match"])
    lead = expected[lead_id]
    lead["group_members"] = list(dict.fromkeys([*(lead.get("group_members") or []), *op["members"]]))
    for member in op["members"]:
        expected[member]["merged_into"] = lead_id
    return {**op, "if_match": expected}


def _ungroup(known: dict[str, dict[str, Any]], op: dict[str, Any], ctx: OpContext) -> bool:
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
