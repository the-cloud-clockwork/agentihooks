"""Freeze and focus records on plan nodes and on lane and kind selectors."""

import copy
import re
import time
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from scripts import ttl
from scripts.swarm_ledger import ledger_enhancement, ports
from scripts.swarm_ledger.ledger_kinds import KINDS
from scripts.swarm_ledger.ledger_tasks import LANES
from scripts.swarm_ledger.op_context import OpContext
from scripts.swarm_ledger.repository.hierarchy import KINDS as NODE_COLLECTIONS
from scripts.swarm_ledger.repository.hierarchy import project
from scripts.swarm_ledger.repository.live_rows import SELECTORS as TASK_SELECTORS
from scripts.swarm_ledger.repository.live_rows import ancestry

OPS = ("freeze_set", "freeze_clear", "freeze_expire")
VERBS = ("freeze", "focus")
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
EVENTS = {"freeze": "frozen", "focus": "focused"}
FILER = "swarm"
FILED = "follow up not critical"
MAX_TEXT = 2000


def resolve_name(name):
    return ports.swarm().naming.resolve_name(name)


def selector(target: str) -> bool:
    return target in SELECTORS


def filing_refusal(doc: dict[str, Any], task: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> str:
    """Why a follow up task being added is refused: urgency without the operator's verified words naming it.
    Admitted, it is frozen unless critical, generated documentation, carrying those words or added without the follow
    up flag (plan slice none), and the reason is empty. The op is the add as sent. The add appends the task only once
    this admits it."""
    from scripts.swarm_ledger import ledger_rank, ledger_relay

    words = ledger_relay.relayed(op, ctx.meta) if op.get("quote") else ""
    if refusal := ledger_rank.urgent_promotion_refusal(task, ledger_rank.quoted("urgent", words)):
        return refusal
    if task.get("critical") or words or ledger_rank.generated(task) or not op.get("follow_up"):
        return ""
    target = f"tasks/{task['id']}"
    row = {"id": f"{op['id']}-freeze", "verb": "freeze", "target": target, "by": FILER, "at": ctx.at, "reason": FILED}
    row["ends_at"] = ctx.at + LIFETIME_MS
    doc.setdefault("freezes", []).append(row)
    ctx.record(FILER, EVENTS["freeze"], target, id=row["id"], reason=FILED)
    ctx.stamp("freezes", FILER)
    return ""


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


def _focus_refusal(doc: dict[str, Any], op: dict[str, Any], graph: dict[str, Any], by: str, words: str) -> str:
    from scripts.swarm_ledger import ledger_rank

    target: str = op["target"]
    closed, permitted = ports.swarm().orders.closed, ordered(by, words)
    frozen = {row["target"] for row in _survivors(doc, op, graph) if row["verb"] == "freeze"}
    for task in doc.get("tasks", []):
        node = f"tasks/{task['id']}"
        if closed(task) or _shielded(task, target, graph, frozen):
            continue
        covers = target in (node, f"lane:{task.get('lane')}", f"kind:{task.get('kind', 'code')}") or target in _above(
            node, graph
        )
        if covers and (refusal := ledger_rank.promotion_refusal(task, permitted)):
            return refusal
    return ""


def _shielded(task: dict[str, Any], target: str, graph: dict[str, Any], frozen: set[str]) -> bool:
    """Whether a freeze the focus keeps sits on the task or on an ancestor nearer than the focus target, so the task
    stays frozen under the focus."""
    chain = ancestry(task, graph)
    return not frozen.isdisjoint(chain[: chain.index(target)] if target in chain else chain)


def _survivors(
    doc: dict[str, Any], op: dict[str, Any], graph: dict[str, Any], permitted: bool = False
) -> list[dict[str, Any]]:
    """The rows the write keeps: those it does not displace and, without the operator's own hand or verified words,
    every freeze on a follow up task, so an unquoted focus never lifts a follow up's freeze. The focus refusal reads
    the unquoted case, the only one it can refuse."""
    tasks: list[dict[str, Any]] = doc.get("tasks", [])
    held: set[str] = set() if permitted else {f"tasks/{task['id']}" for task in tasks if task.get("follow_up")}
    rows: list[dict[str, Any]] = doc.get("freezes", [])
    return [
        row for row in rows if not _displaced(row, op, graph) or (row["verb"] == "freeze" and row["target"] in held)
    ]


def ordered(by: str, words: str) -> bool:
    """Whether the write carries the operator's own hand or his verified words."""
    return by == "operator" or bool(words)


@dataclass
class _WriteIndex:
    doc: dict[str, Any]
    target: str = ""
    graph: dict[str, Any] = field(default_factory=dict)
    found: dict[str, frozenset[str]] = field(default_factory=dict, init=False)

    @cached_property
    def names(self) -> dict[str, tuple[str, ...]]:
        """The names his words can point at: each lane and kind selector by its address or by its word beside the
        selector's name, each plan, phase, slice and task by its bare id or its title, and each freeze row target the
        ledger no longer holds by its bare id."""
        names = {target: (target, " ".join(reversed(target.split(":")))) for target in SELECTORS}
        for collection in NODE_COLLECTIONS:
            for item in self.doc.get(collection) or []:
                found = (item.get("id"), item.get("title"))
                names[f"{collection}/{item.get('id')}"] = tuple(name for name in found if isinstance(name, str))
        for row in self.doc.get("freezes") or []:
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

    @cached_property
    def selectors(self) -> set[str]:
        return {
            f"{name}:{read(task)}"
            for task in self.doc.get("tasks") or []
            if self.target in ancestry(task, self.graph)
            for name, read in TASK_SELECTORS.items()
        }


def _set(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    graph = project(doc)[0]
    op = _planned(doc, op)
    target: str = op["target"]
    index = _WriteIndex(doc, target, graph)
    if not selector(target) and target not in graph:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    try:
        _ends(op, ctx, by)
    except ttl.TtlError as error:
        ctx.refused.append(f"{op['op']} refused: {error}")
        return False
    verb: str = op["verb"]
    if verb == "focus" and (refusal := _focus_refusal(doc, op, graph, by, words)):
        ctx.refused.append(refusal)
        return False
    rows: list[dict[str, Any]] = doc.setdefault("freezes", [])
    write_ordered = ordered(by, words)
    if op.get("lock") == "on" and not write_ordered:
        ctx.refused.append(f"{op['op']} refused: a lock on {target} needs his verified words")
        return False
    guard = next((row for row in rows if _held(row, op, index) and not _released(row, doc, op, by, words, index)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {guard['verb']} {guard['target']} is operator ordered")
        return False
    kept = _survivors(doc, op, graph, write_ordered)
    present = any(row["verb"] == verb and row["target"] == target for row in rows)
    top = op.get("position") == "top"
    if kept == rows and present and not op.get("position"):
        return True
    existing = next((row for row in kept if row["verb"] == verb and row["target"] == target), None)
    kept = [row for row in kept if not (row["verb"] == verb and row["target"] == target)]
    if existing is not None and existing.get("locked") and not _released(existing, doc, op, by, words, index):
        row = dict(existing)
    else:
        row = _row(op, ctx, by, words)
    at = next((i for i, r in enumerate(kept) if r["verb"] == "focus"), len(kept)) if top else len(kept)
    doc["freezes"] = [*kept[:at], row, *kept[at:]]
    ctx.record(by, EVENTS[verb], target, id=op["id"], reason=row["reason"])
    ctx.stamp("freezes", by)
    return True


def _planned(doc: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    """The op with a focus sent on a plan lane task moved onto the work that task plans: the task it enhances, else its
    phase. Focus coverage follows ancestry, where the tasks a planner adds hang under the phase and never under its plan
    task, so the focus keeps covering them once the plan task is done. Only a plan lane task pays for the projection."""
    if op["verb"] != "focus":
        return op
    task_id = op["target"].removeprefix("tasks/")
    task: dict[str, Any] = next((row for row in doc.get("tasks", []) if row["id"] == task_id), {})
    if task.get("lane") != "plan":
        return op
    graph = project(doc)[0]
    nodes = [
        f"{kind}/{name}" for kind, name in (("tasks", task.get("enhances")), ("phases", task.get("phase"))) if name
    ]
    return {**op, "target": next((node for node in nodes if node in graph), op["target"])}


def _row(op: dict[str, Any], ctx: OpContext, by: str, words: str) -> dict[str, Any]:
    """A new freeze row; an operator ordered write locks it with his words unless it claims lock off."""
    row: dict[str, Any] = {"id": op["id"], "verb": op["verb"], "target": op["target"], "by": by, "at": ctx.at}
    row["reason"] = op.get("reason", "")
    row["ends_at"] = _ends(op, ctx, by)
    if ordered(by, words) and op.get("lock") != "off":
        row = {**row, **({"quote": words} if words else {}), "locked": True}
    return row


def _ends(op: dict[str, Any], ctx: OpContext, by: str) -> int:
    """When the row the op writes ends: seven days out, or its ttl_ms out, above seven days for the operator only."""
    return ttl.ends_at(ctx.at, op.get("ttl_ms"), operator=by == "operator")


def _held(row: dict[str, Any], op: dict[str, Any], index: _WriteIndex) -> bool:
    if not row.get("locked"):
        return False
    beneath = op["verb"] == "freeze" and row["verb"] == "focus" and _beneath(row["target"], index)
    return beneath or _displaced(row, op, index.graph)


def _beneath(focus: str, index: _WriteIndex) -> bool:
    if not selector(focus):
        return focus in _above(index.target, index.graph)
    return focus in index.selectors


def _released(
    row: dict[str, Any], doc: dict[str, Any], op: dict[str, Any], by: str, words: str, index: _WriteIndex
) -> bool:
    """Whether the write may displace, clear or rewrite the operator ordered row: his own hand, or his verified words
    recorded after the row was written, in a message that holds no row's quote, that no row's quote holds, and that
    names the row or the write's target whenever it names a ledger item or a lane or kind selector."""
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


def _exposure_refusal(doc: dict[str, Any], target: str, by: str, words: str) -> str:
    """Why lifting the freezes on a task is refused: a focus on another node already covers that follow up, so the lift
    promotes it and needs the operator's verified words."""
    from scripts.swarm_ledger import ledger_rank

    task = next((task for task in doc.get("tasks", []) if f"tasks/{task['id']}" == target), None)
    if task is None or ports.swarm().orders.closed(task):
        return ""
    reach = {f"lane:{task.get('lane')}", f"kind:{task.get('kind', 'code')}", *_above(target, project(doc)[0])}
    if not any(row["verb"] == "focus" and row["target"] in reach for row in doc["freezes"]):
        return ""
    return ledger_rank.promotion_refusal(task, ordered(by, words), f"unfreeze {target}")


def _clear(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    """Unfreeze the target: every row on it, and for a plan task the focus stored for it on the work it plans, never a
    freeze there. The rows are matched inline, so the writer calls no function per freeze row."""
    target: str = op["target"]
    rows: list[dict[str, Any]] = doc.get("freezes", [])
    index = _WriteIndex(doc)
    focus: str = _planned(doc, {"verb": "focus", "target": target})["target"]
    gone = [row for row in rows if row["target"] == target or row["verb"] == "focus" and row["target"] == focus]
    if not gone and not selector(target) and target not in project(doc)[0]:
        ctx.refused.append(f"{op['op']} refused: target {target} does not exist")
        return False
    guard = next((row for row in gone if row.get("locked") and not _released(row, doc, op, by, words, index)), None)
    if guard is not None:
        ctx.refused.append(f"{op['op']} refused: {guard['verb']} {guard['target']} is operator ordered")
        return False
    if gone and (refusal := _exposure_refusal(doc, target, by, words)):
        ctx.refused.append(refusal)
        return False
    if gone:
        dropped = {id(row) for row in gone}
        doc["freezes"] = [row for row in rows if id(row) not in dropped]
        cleared = [row["target"] for row in gone]
        ctx.record(by, "unfrozen", target, id=op["id"], cleared=cleared, reason=op.get("reason", ""))
        ctx.stamp("freezes", by)
    return True


def ends(row: dict[str, Any]) -> int:
    """When the row ends: its end date, or for a row written before rows carried one, its age limit."""
    return row.get("ends_at", row["at"] + LIFETIME_MS)


def _expire(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, by: str, words: str) -> bool:
    """Drop every freeze and focus whose end date has come, locked rows included: the end date is part of the order."""
    rows: list[dict[str, Any]] = doc.get("freezes") or []
    gone = [row for row in rows if ends(row) <= ctx.at]
    if gone:
        doc["freezes"] = [row for row in rows if ends(row) > ctx.at]
        cleared = [row["target"] for row in gone]
        ctx.record(by, "unfrozen", "freezes", id=op["id"], cleared=cleared, reason=EXPIRED)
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


@dataclass
class _Undo:
    """The ledger as the write found it: the freeze write only rebinds its freezes, so a shallow copy holds it until
    the reconcile is about to change rows in place, and save then copies it deeply once."""

    doc: dict[str, Any]
    copied: bool = False

    def save(self) -> None:
        if not self.copied:
            self.doc = copy.deepcopy(self.doc)
            self.copied = True


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    from scripts.swarm_ledger.repository import mutation

    found = _writer(op, ctx)
    if found is None:
        return False
    by, words = found
    index = ledger_enhancement.freeze_index(doc)
    undo = _Undo(dict(doc))
    held = (dict(ctx.stamps), len(ctx.events), ctx.dirty, len(ctx.dropped))
    refusals = len(ctx.refused)
    applied = WRITES[op["op"]](doc, op, ctx, by, words)
    if applied:
        ledger_enhancement.reconcile(doc, index, ctx, undo.save)
    if len(ctx.refused) > refusals:
        mutation.roll_back(doc, ctx, (undo.doc, *held), [op], [])  # pyright: ignore[reportUnknownMemberType]
        return False
    return applied


def lines(doc: dict) -> list[str]:
    return [
        f"{row['verb']}  {row['target']}  by {row['by']}  at "
        + time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(row["at"] / 1000))
        + (f"  {row['reason']}" if row.get("reason") else "")
        for row in doc.get("freezes", [])
    ]
