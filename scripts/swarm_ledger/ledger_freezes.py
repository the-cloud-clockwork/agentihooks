"""Freeze and focus records on plan nodes and on lane and kind selectors."""

import re
import time
from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.ledger_kinds import KINDS
from scripts.swarm_ledger.ledger_tasks import LANES
from scripts.swarm_ledger.op_context import OpContext
from scripts.swarm_ledger.repository.hierarchy import project

OPS = ("freeze_set", "freeze_clear")
VERBS = ("freeze", "focus")
NODE_RE = re.compile(r"^(plans|phases|slices|tasks)/[^/\s]+$")
SELECTORS = frozenset({*(f"lane:{lane}" for lane in LANES), *(f"kind:{kind}" for kind in KINDS)})
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
DISPATCH = "dispatch"
FULL = "full"
FIELDS = {
    "freeze_set": ("verb", "target", "reason", "quote", "position", "only"),
    "freeze_clear": ("target", "reason", "quote"),
}
POSITIONS = ("top", "bottom")
EVENTS = {"freeze": "frozen", "focus": "focused"}
MAX_TEXT = 2000


def resolve_name(name):
    return ports.swarm().naming.resolve_name(name)


def selector(target: str) -> bool:
    return target in SELECTORS


def follow_up(doc: dict[str, Any], task: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    """Admit a follow up task being added: refuse urgency without the operator's verified words, then freeze the task
    unless it is critical, carries those words or stands under an operator order. The freeze is written against the
    ledger with the task in it, because the add appends the task only after this admits it."""
    from scripts.swarm_ledger import ledger_rank, ledger_relay

    words = ledger_relay.relayed(op, ctx.meta) if op.get("quote") else ""
    if refusal := ledger_rank.urgent_promotion_refusal(task, op["by"], words):
        ctx.refused.append(refusal)
        return False
    filed = {**doc, "tasks": [*doc.get("tasks", []), task]}
    if task.get("critical") or words or task["id"] in ports.swarm().orders.stamps(filed):
        return True
    freeze = {"op": "freeze_set", "id": f"{op['id']}-freeze", "verb": "freeze", "target": f"tasks/{task['id']}"}
    _set(filed, {**freeze, "reason": "follow up not critical"}, ctx, "swarm", "")
    doc["freezes"] = filed["freezes"]
    return True


def check(op):
    if set(op) - {"op", "id", "by", *FIELDS[op["op"]]}:
        raise ValueError(f"{op['op']} takes only {' '.join(FIELDS[op['op']])}")
    by = op.get("by")
    if by is not None and (not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator"):
        raise ValueError("invalid freeze author")
    if op["op"] == "freeze_set" and op.get("verb") not in VERBS:
        raise ValueError("freeze_set needs verb freeze or focus")
    if (op.get("position") or op.get("only")) and op.get("verb") != "focus":
        raise ValueError("position and only apply to a focus")
    if op.get("position", "bottom") not in POSITIONS or not isinstance(op.get("only", False), bool):
        raise ValueError("position is top or bottom and only is true or false")
    target = op.get("target")
    if not isinstance(target, str) or not (NODE_RE.match(target) or selector(target)):
        raise ValueError("a freeze target is a plan, phase, slice or task address")
    if any(not isinstance(op.get(key, ""), str) or len(op.get(key, "")) > MAX_TEXT for key in ("reason", "quote")):
        raise ValueError("reason and quote must be text")


def autonomy(slug: str) -> str:
    from redis import RedisError

    SwarmError, connect = ports.swarm().store.SwarmError, ports.swarm().store.connect

    try:
        return connect().config(slug).autonomy
    except (SwarmError, RedisError):
        return ""


def author(op: dict, ctx: OpContext) -> tuple[str, str] | None:
    """(writer, the operator's quoted words) when the op may write freezes, else None."""
    import ledger_relay

    by = op.get("by")
    if by is None:
        return "operator", op.get("quote")
    if ports.swarm().naming.lane_of(resolve_name(by)) == DISPATCH:
        if autonomy(ctx.slug) == FULL:
            return by, ""
        ctx.refused.append(f"{op['op']} refused: dispatcher {by} requires full autonomy")
        return None
    if ctx.meta["members"].get(by, {}).get("role") != "orchestrator":
        ctx.refused.append(f"{op['op']} refused: {by} is not an orchestrator of this ledger")
        return None
    words = ledger_relay.verified(by, op["quote"]) if op.get("quote") else ""
    return by, words


def _focus_refusal(doc: dict[str, Any], target: str, graph: dict[str, Any], by: str, words: str) -> str:
    from scripts.swarm_ledger import ledger_rank

    closed = ports.swarm().orders.closed
    for task in doc.get("tasks", []):
        if closed(task):
            continue
        node = f"tasks/{task['id']}"
        covers = target in (node, f"lane:{task.get('lane')}", f"kind:{task.get('kind', 'code')}") or target in _above(
            node, graph
        )
        if covers and (refusal := ledger_rank.promotion_refusal(task, by, words)):
            return refusal
    return ""


def _set(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    target: str = op["target"]
    graph = project(doc)[0]
    if not selector(target) and target not in graph:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    verb: str = op["verb"]
    if verb == "focus" and (refusal := _focus_refusal(doc, target, graph, by, words)):
        ctx.refused.append(refusal)
        return False
    rows: list[dict[str, Any]] = doc.setdefault("freezes", [])
    kept = [row for row in rows if not _displaced(row, op, graph)]
    present = any(row["verb"] == verb and row["target"] == target for row in rows)
    top = op.get("position") == "top"
    if kept == rows and present and not op.get("position"):
        return True
    kept = [row for row in kept if not (row["verb"] == verb and row["target"] == target)]
    row: dict[str, Any] = {"id": op["id"], "verb": verb, "target": target, "by": by, "at": ctx.at}
    row = {**row, "reason": op.get("reason", ""), **({"quote": words} if words else {})}
    at = next((i for i, r in enumerate(kept) if r["verb"] == "focus"), len(kept)) if top else len(kept)
    doc["freezes"] = [*kept[:at], row, *kept[at:]]
    ctx.record(by, EVENTS[verb], target, id=op["id"], reason=row["reason"])
    ctx.stamp("freezes", by)
    return True


def _displaced(row: dict[str, Any], op: dict[str, Any], graph: dict[str, Any]) -> bool:
    """A focus drops the freezes on its target and beneath it, and with only every other focus; a freeze drops the
    focus on its own target."""
    target: str = op["target"]
    if op["verb"] == "freeze":
        return row["verb"] == "focus" and row["target"] == target
    if row["verb"] == "focus":
        return op.get("only") is True and row["target"] != target
    return row["target"] == target or target in _above(row["target"], graph)


def _above(node: str, graph: dict[str, Any], below: tuple[str, ...] = ()) -> tuple[str, ...]:
    up: str | None = (graph.get(node) or (None, None))[1]
    if up is None:
        return below
    if up in below:
        return below
    return _above(up, graph, (*below, up))


def _clear(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str) -> bool:
    target: str = op["target"]
    rows: list[dict[str, Any]] = doc.get("freezes", [])
    gone = [row for row in rows if row["target"] == target]
    if not gone and not selector(target) and target not in project(doc)[0]:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    if gone:
        doc["freezes"] = [row for row in rows if row["target"] != target]
        cleared = [row["target"] for row in gone]
        ctx.record(by, "unfrozen", target, id=op["id"], cleared=cleared, reason=op.get("reason", ""))
        ctx.stamp("freezes", by)
    return True


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    found = author(op, ctx)
    if found is None:
        return False
    by, words = found
    return _set(doc, op, ctx, by, words) if op["op"] == "freeze_set" else _clear(doc, op, ctx, by)


def lines(doc: dict) -> list[str]:
    return [
        f"{row['verb']}  {row['target']}  by {row['by']}  at "
        + time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["at"] / 1000))
        + (f"  {row['reason']}" if row.get("reason") else "")
        for row in doc.get("freezes", [])
    ]
