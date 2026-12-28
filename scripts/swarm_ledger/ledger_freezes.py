"""Focus records on plan nodes and on lane and kind selectors, held in the ledger's freezes collection."""

import re
import time
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from scripts import ttl
from scripts.swarm_ledger import ports
from scripts.swarm_ledger.ledger_kinds import KINDS
from scripts.swarm_ledger.ledger_tasks import LANES
from scripts.swarm_ledger.op_context import OpContext
from scripts.swarm_ledger.repository.hierarchy import KINDS as NODE_COLLECTIONS
from scripts.swarm_ledger.repository.hierarchy import project

OPS = ("freeze_set", "freeze_clear", "freeze_expire")
FOCUS = "focus"
NODE_RE = re.compile(r"^(plans|phases|slices|tasks)/[^/\s]+$")
SELECTORS = frozenset({*(f"lane:{lane}" for lane in LANES), *(f"kind:{kind}" for kind in KINDS)})
AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
DISPATCH = "dispatch"
FULL = "full"
FIELDS = {
    "freeze_set": ("verb", "target", "reason", "quote", "position", "only", "lock", "ttl_ms"),
    "freeze_clear": ("target", "reason", "quote"),
    "freeze_expire": (),
}
LIFETIME_MS = ttl.DEFAULT_TTL_MS
EXPIRED = "ended by age"
POSITIONS = ("top", "bottom")
LOCKS = ("on", "off")
FOCUSED, UNFROZEN = "focused", "unfrozen"
FILER = "swarm"
MAX_TEXT = 2000


def resolve_name(name):
    return ports.swarm().naming.resolve_name(name)


def selector(target: str) -> bool:
    return target in SELECTORS


def focuses(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The focus rows of the ledger, without the rows a server that still had the freeze verb stored."""
    return [row for row in doc.get("freezes") or [] if row["verb"] == FOCUS]


def filing_refusal(task: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> str:
    """Why a follow up task being added is refused: urgency without the operator's verified words naming it. The op is
    the add as sent."""
    from scripts.swarm_ledger import ledger_rank, ledger_relay

    words = ledger_relay.relayed(op, ctx.meta) if op.get("quote") else ""
    return ledger_rank.urgent_promotion_refusal(task, ledger_rank.quoted("urgent", words))


def check(op: dict[str, Any]) -> None:
    if set(op) - {"op", "id", "by", *FIELDS[op["op"]]}:
        raise ValueError(f"{op['op']} takes only {' '.join(FIELDS[op['op']])}")
    if op["op"] == "freeze_expire":
        if op.get("by") != FILER:
            raise ValueError("freeze_expire is the swarm's")
        return
    by = op.get("by")
    if by is not None and (not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator"):
        raise ValueError("invalid freeze author")
    if op["op"] == "freeze_set" and not isinstance(op.get("verb"), str):
        raise ValueError("freeze_set needs verb focus")
    if op.get("position", "bottom") not in POSITIONS or not isinstance(op.get("only", False), bool):
        raise ValueError("position is top or bottom and only is true or false")
    target = op.get("target")
    if not isinstance(target, str) or not (NODE_RE.match(target) or selector(target)):
        raise ValueError("a focus target is a plan, phase, slice or task address")
    if any(not isinstance(op.get(key, ""), str) or len(op.get(key, "")) > MAX_TEXT for key in ("reason", "quote")):
        raise ValueError("reason and quote must be text")
    if "lock" in op and op["lock"] not in LOCKS:
        raise ValueError("lock is on or off")
    if "ttl_ms" in op and (type(op["ttl_ms"]) is not int or op["ttl_ms"] < 1):
        raise ValueError("ttl_ms is a positive count of milliseconds")


def autonomy(slug: str) -> str:
    from scripts.storage.errors import StoreError

    SwarmError, connect = ports.swarm().store.SwarmError, ports.swarm().store.connect

    try:
        return connect().config(slug).autonomy
    except (SwarmError, StoreError):
        return ""


def author(op: dict, ctx: OpContext) -> tuple[str, str] | None:
    """(writer, the operator's quoted words) when the op may write freezes, else None."""
    from scripts.swarm_ledger import ledger_relay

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


def _focus_refusal(doc: dict[str, Any], target: str, by: str, words: str) -> str:
    """Why a focus is refused: without the operator's verified words it names an open follow up task itself. A focus on
    a wider target takes the follow ups under it along, and the claim order keeps those last."""
    from scripts.swarm_ledger import ledger_rank

    closed = ports.swarm().orders.closed
    task = next((task for task in doc.get("tasks", []) if f"tasks/{task['id']}" == target), None)
    return "" if task is None or closed(task) else ledger_rank.promotion_refusal(task, ordered(by, words))


def ordered(by: str, words: str) -> bool:
    """Whether the write carries the operator's own hand or his verified words."""
    return by == "operator" or bool(words)


@dataclass
class _WriteIndex:
    doc: dict[str, Any]
    found: dict[str, frozenset[str]] = field(default_factory=dict, init=False)

    @cached_property
    def names(self) -> dict[str, tuple[str, ...]]:
        """The names his words can point at: each lane and kind selector by its address or by its word beside the
        selector's name, each plan, phase, slice and task by its bare id or its title, and each focus row target the
        ledger no longer holds by its bare id."""
        names = {target: (target, " ".join(reversed(target.split(":")))) for target in SELECTORS}
        for collection in NODE_COLLECTIONS:
            for item in self.doc.get(collection) or []:
                found = (item.get("id"), item.get("title"))
                names[f"{collection}/{item.get('id')}"] = tuple(name for name in found if isinstance(name, str))
        for row in focuses(self.doc):
            names.setdefault(row["target"], (re.split(r"[/:]", row["target"])[1],))
        return names

    def named(self, message: str) -> frozenset[str]:
        if message not in self.found:
            lowered = message.lower()
            self.found[message] = frozenset(
                target
                for target, names in self.names.items()
                if any(_word(message, name) for name in names if all(word in lowered for word in name.lower().split()))
            )
        return self.found[message]


def _set(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    if op["verb"] != FOCUS:
        ctx.refused.append(f"{op['op']} refused: the ledger takes no {op['verb']}, only a focus")
        return False
    graph = project(doc)[0]
    op = _planned(doc, op)
    target: str = op["target"]
    index = _WriteIndex(doc)
    if not selector(target) and target not in graph:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    try:
        _ends(op, ctx, by)
    except ttl.TtlError as error:
        ctx.refused.append(f"{op['op']} refused: {error}")
        return False
    if refusal := _focus_refusal(doc, target, by, words):
        ctx.refused.append(refusal)
        return False
    rows = focuses(doc)
    if op.get("lock") == "on" and not ordered(by, words):
        ctx.refused.append(f"{op['op']} refused: a lock on {target} needs his verified words")
        return False
    displaced = [row for row in rows if op.get("only") is True and row["target"] != target]
    guard = next((row for row in displaced if _guarded(row, doc, op, by, words, index)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {FOCUS} {guard['target']} is operator ordered")
        return False
    existing = next((row for row in rows if row["target"] == target), None)
    if existing is not None and not displaced and not op.get("position"):
        return True
    kept = [] if op.get("only") is True else [row for row in rows if row["target"] != target]
    if existing is not None and _guarded(existing, doc, op, by, words, index):
        row = dict(existing)
    else:
        row = _row(op, ctx, by, words)
    at = 0 if op.get("position") == "top" else len(kept)
    doc["freezes"] = [*kept[:at], row, *kept[at:]]
    ctx.record(by, FOCUSED, target, id=op["id"], reason=row["reason"])
    ctx.stamp("freezes", by)
    return True


def _planned(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    """The op with a focus sent on a plan lane task moved onto the work that task plans, its phase.
    Focus coverage follows ancestry, where the tasks a planner adds hang under the phase and never under its plan
    task, so the focus keeps covering them once the plan task is done. Only a plan lane task pays for the projection."""
    task_id = op["target"].removeprefix("tasks/")
    task: dict[str, Any] = next((row for row in doc.get("tasks", []) if row["id"] == task_id), {})
    if task.get("lane") != "plan":
        return op
    phase = f"phases/{task.get('phase')}"
    return {**op, "target": phase} if phase in project(doc)[0] else op


def _row(op: dict[str, Any], ctx: OpContext, by: str, words: str) -> dict[str, Any]:
    """A new focus row; an operator ordered write locks it with his words unless it claims lock off."""
    row: dict[str, Any] = {"id": op["id"], "verb": FOCUS, "target": op["target"], "by": by, "at": ctx.at}
    row["reason"] = op.get("reason", "")
    row["ends_at"] = _ends(op, ctx, by)
    if ordered(by, words) and op.get("lock") != "off":
        row = {**row, **({"quote": words} if words else {}), "locked": True}
    return row


def _ends(op: dict[str, Any], ctx: OpContext, by: str) -> int:
    """When the row the op writes ends: seven days out, or its ttl_ms out, above seven days for the operator only."""
    return ttl.ends_at(ctx.at, op.get("ttl_ms"), operator=by == "operator")


def _guarded(
    row: dict[str, Any], doc: dict[str, Any], op: dict[str, Any], by: str, words: str, index: _WriteIndex
) -> bool:
    """Whether the row is locked and this write may not touch it."""
    return bool(row.get("locked")) and not _released(row, doc, op, by, words, index)


def _released(
    row: dict[str, Any], doc: dict[str, Any], op: dict[str, Any], by: str, words: str, index: _WriteIndex
) -> bool:
    """Whether the write may displace, clear or rewrite the operator ordered row: his own hand, or his verified words
    recorded after the row was written, in a message that holds no row's quote, that no row's quote holds, and that
    names the row or the write's target whenever it names a ledger item or a lane or kind selector."""
    from scripts.swarm_ledger import ledger_relay

    if by == "operator":
        return True
    if not words:
        return False
    now = time.time()
    quote: str = op["quote"]
    message = ledger_relay.recorded(by, quote, within=now - row["at"] / 1000, now=now)
    stored = [held for held in (other.get("quote") for other in focuses(doc)) if held]
    fresh = _holds(message, quote) and not any(_holds(held, quote) or _holds(message, held) for held in stored)
    return fresh and _bound(message, row, op, index)


def _bound(message: str, row: dict[str, Any], op: dict[str, Any], index: _WriteIndex) -> bool:
    """Whether his message is tied to the write: it names the row or the write's target, or names no ledger item and no
    lane or kind selector."""
    named = index.named(message)
    return not named or not named.isdisjoint((row["target"], op["target"]))


def _word(text: str, name: str) -> bool:
    """Whether the text holds the name as whole words, whatever their case and spacing."""
    words = name.split()
    pattern = r"(?<![\w-])" + r"\s+".join(map(re.escape, words)) + r"(?![\w-])"
    return bool(words) and bool(re.search(pattern, text, re.IGNORECASE))


def _holds(text: str, words: str) -> bool:
    """Whether the text already holds the words, whatever their case and spacing."""
    return bool(re.search(r"\s+".join(map(re.escape, words.split())), text, re.IGNORECASE))


def _clear(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    """End the focus on the target, and for a plan task the focus stored for it on the work it plans."""
    target: str = op["target"]
    rows = focuses(doc)
    index = _WriteIndex(doc)
    named = {target, _planned(doc, op)["target"]}
    gone = [row for row in rows if row["target"] in named]
    if not gone and not selector(target) and target not in project(doc)[0]:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    guard = next((row for row in gone if _guarded(row, doc, op, by, words, index)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {FOCUS} {guard['target']} is operator ordered")
        return False
    if gone:
        doc["freezes"] = [row for row in rows if row["target"] not in named]
        cleared = [row["target"] for row in gone]
        ctx.record(by, UNFROZEN, target, id=op["id"], cleared=cleared, reason=op.get("reason", ""))
        ctx.stamp("freezes", by)
    return True


def ends(row: dict[str, Any]) -> int:
    """When the row ends: its end date, or for a row written before rows carried one, its age limit."""
    return row.get("ends_at", row["at"] + LIFETIME_MS)


def ended(row: dict[str, Any], now: int) -> bool:
    """Whether the row leaves the ledger: its end date has come, or it is a stored row of the deleted freeze verb."""
    return row["verb"] != FOCUS or ends(row) <= now


def _expire(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    """Drop every focus whose end date has come, locked rows included: the end date is part of the order. A stored
    freeze goes with them unnamed, since a cleared target reads as a focus that ended."""
    rows: list[dict[str, Any]] = doc.get("freezes") or []
    kept = [row for row in rows if not ended(row, ctx.at)]
    if len(kept) == len(rows):
        return True
    cleared = [row["target"] for row in focuses(doc) if ends(row) <= ctx.at]
    doc["freezes"] = kept
    ctx.dirty = True
    if cleared:
        ctx.record(by, UNFROZEN, "freezes", id=op["id"], cleared=cleared, reason=EXPIRED)
    ctx.stamp("freezes", by)
    return True


def _writer(op: dict[str, Any], ctx: OpContext) -> tuple[str, str] | None:
    if op["op"] != "freeze_expire":
        return author(op, ctx)
    if op.get("by") == FILER:
        return FILER, ""
    ctx.refused.append(f"{op['op']} refused: only the swarm ends freezes by age")
    return None


WRITES = {"freeze_set": _set, "freeze_clear": _clear, "freeze_expire": _expire}


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    found = _writer(op, ctx)
    return found is not None and WRITES[op["op"]](doc, op, ctx, *found)


def lines(doc: dict[str, Any]) -> list[str]:
    return [
        f"{row['verb']}  {row['target']}  by {row['by']}  at "
        + time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["at"] / 1000))
        + (f"  {row['reason']}" if row.get("reason") else "")
        for row in focuses(doc)
    ]
