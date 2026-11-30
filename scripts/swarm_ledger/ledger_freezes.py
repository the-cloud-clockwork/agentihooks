"""Freeze and focus records on plan nodes and on lane and kind selectors."""

import re
import time
from typing import Any

from scripts.swarm_ledger import ports
from scripts.swarm_ledger.ledger_kinds import KINDS
from scripts.swarm_ledger.ledger_tasks import LANES
from scripts.swarm_ledger.op_context import OpContext
from scripts.swarm_ledger.repository.hierarchy import project
from scripts.swarm_ledger.repository.live_rows import ancestry, covers

OPS = ("freeze_set", "freeze_clear")
VERBS = ("freeze", "focus")
NODE_RE = re.compile(r"^(plans|phases|slices|tasks)/[^/\s]+$")
SELECTORS = frozenset({*(f"lane:{lane}" for lane in LANES), *(f"kind:{kind}" for kind in KINDS)})
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
DISPATCH = "dispatch"
FULL = "full"
FIELDS = {
    "freeze_set": ("verb", "target", "reason", "quote", "position", "only", "lock"),
    "freeze_clear": ("target", "reason", "quote"),
}
POSITIONS = ("top", "bottom")
LOCKS = ("on", "off")
EVENTS = {"freeze": "frozen", "focus": "focused"}
MAX_TEXT = 2000


def resolve_name(name):
    return ports.swarm().naming.resolve_name(name)


def selector(target: str) -> bool:
    return target in SELECTORS


def check(op: dict[str, Any]) -> None:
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
    if "lock" in op and op["lock"] not in LOCKS:
        raise ValueError("lock is on or off")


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


def ordered(by: str, words: str) -> bool:
    """Whether the write carries the operator's own hand or his verified words."""
    return by == "operator" or bool(words)


def _set(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    target: str = op["target"]
    graph = project(doc)[0]
    if not selector(target) and target not in graph:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    verb: str = op["verb"]
    rows: list[dict[str, Any]] = doc.setdefault("freezes", [])
    write_ordered = ordered(by, words)
    if op.get("lock") == "on" and not write_ordered:
        ctx.refused.append(f"{op['op']} refused: a lock on {target} needs his verified words")
        return False
    guard = next((row for row in rows if _held(row, op, doc, graph) and not _released(row, doc, op, by, words)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {guard['verb']} {guard['target']} is operator ordered")
        return False
    kept = [row for row in rows if not _displaced(row, op, graph)]
    present = any(row["verb"] == verb and row["target"] == target for row in rows)
    top = op.get("position") == "top"
    if kept == rows and present and not op.get("position"):
        return True
    existing = next((row for row in kept if row["verb"] == verb and row["target"] == target), None)
    kept = [row for row in kept if not (row["verb"] == verb and row["target"] == target)]
    if existing is not None and existing.get("locked") and not _released(existing, doc, op, by, words):
        row = dict(existing)
    else:
        row = _row(op, ctx, by, words)
    at = next((i for i, r in enumerate(kept) if r["verb"] == "focus"), len(kept)) if top else len(kept)
    doc["freezes"] = [*kept[:at], row, *kept[at:]]
    ctx.record(by, EVENTS[verb], target, id=op["id"], reason=row["reason"])
    ctx.stamp("freezes", by)
    return True


def _row(op: dict[str, Any], ctx: OpContext, by: str, words: str) -> dict[str, Any]:
    """A new freeze row; an operator ordered write locks it with his words unless it claims lock off."""
    row: dict[str, Any] = {"id": op["id"], "verb": op["verb"], "target": op["target"], "by": by, "at": ctx.at}
    row["reason"] = op.get("reason", "")
    if ordered(by, words) and op.get("lock") != "off":
        row = {**row, **({"quote": words} if words else {}), "locked": True}
    return row


def _held(row: dict[str, Any], op: dict[str, Any], doc: dict[str, Any], graph: dict[str, Any]) -> bool:
    """Whether the write would displace an operator ordered row, or freeze work his ordered focus selects."""
    if not row.get("locked"):
        return False
    beneath = op["verb"] == "freeze" and row["verb"] == "focus" and _beneath(row["target"], op["target"], doc, graph)
    return beneath or _displaced(row, op, graph)


def _beneath(focus: str, node: str, doc: dict[str, Any], graph: dict[str, Any]) -> bool:
    """Whether a freeze on the node holds back work the focus selects: a node beneath a focused node, or for a lane or
    kind focus a task that focus selects or a node above one."""
    if not selector(focus):
        return focus in _above(node, graph)
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    return any(covers(focus, task, []) and node in ancestry(task, graph) for task in tasks)


def _released(row: dict[str, Any], doc: dict[str, Any], op: dict[str, Any], by: str, words: str) -> bool:
    """Whether the write may displace, clear or rewrite the operator ordered row: his own hand, or his verified words
    recorded after the row was written, in a message that holds no row's quote, that no row's quote holds, and that
    names the row or the write's target whenever it names a freeze target."""
    import ledger_relay

    if by == "operator":
        return True
    if not words:
        return False
    now = time.time()
    quote: str = op["quote"]
    rows: list[dict[str, Any]] = doc.get("freezes") or []
    message = ledger_relay.recorded(by, quote, within=now - row["at"] / 1000, now=now)
    stored = [held for held in (other.get("quote") for other in rows) if held]
    fresh = _holds(message, quote) and not any(_holds(held, quote) or _holds(message, held) for held in stored)
    return fresh and _bound(message, row, op, doc)


def _bound(message: str, row: dict[str, Any], op: dict[str, Any], doc: dict[str, Any]) -> bool:
    """Whether his message is tied to the write: it names the row or the write's target, or names no freeze target."""
    rows: list[dict[str, Any]] = doc.get("freezes") or []
    candidates: set[str] = {*(other["target"] for other in rows), op["target"]}
    named = {target for target in candidates if _names(message, target, doc)}
    return not named or not named.isdisjoint((row["target"], op["target"]))


def _names(text: str, target: str, doc: dict[str, Any]) -> bool:
    """Whether the text names the target by its address, its bare id or the title of its ledger item."""
    bare = re.split(r"[/:]", target)[-1]
    items: list[dict[str, Any]] = doc.get(target.split("/")[0]) or []
    titles = [item.get("title") for item in items if item.get("id") == bare]
    return any(_word(text, name) for name in (target, bare, *titles) if isinstance(name, str))


def _word(text: str, name: str) -> bool:
    """Whether the text holds the name as whole words, whatever their case and spacing."""
    words = name.split()
    pattern = r"(?<![\w-])" + r"\s+".join(map(re.escape, words)) + r"(?![\w-])"
    return bool(words) and bool(re.search(pattern, text, re.IGNORECASE))


def _holds(text: str, words: str) -> bool:
    """Whether the text already holds the words, whatever their case and spacing."""
    return bool(re.search(r"\s+".join(map(re.escape, words.split())), text, re.IGNORECASE))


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


def _clear(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    target: str = op["target"]
    rows: list[dict[str, Any]] = doc.get("freezes", [])
    gone = [row for row in rows if row["target"] == target]
    if not gone and not selector(target) and target not in project(doc)[0]:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    guard = next((row for row in gone if row.get("locked") and not _released(row, doc, op, by, words)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {guard['verb']} {guard['target']} is operator ordered")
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
    return _set(doc, op, ctx, by, words) if op["op"] == "freeze_set" else _clear(doc, op, ctx, by, words)


def lines(doc: dict) -> list[str]:
    return [
        f"{row['verb']}  {row['target']}  by {row['by']}  at "
        + time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["at"] / 1000))
        + (f"  {row['reason']}" if row.get("reason") else "")
        for row in doc.get("freezes", [])
    ]
