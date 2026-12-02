import threading
from dataclasses import fields
from typing import Any, Protocol, TypeGuard, cast

from scripts.swarm_ledger import ledger_closed, models, ports
from scripts.swarm_ledger.repository import hierarchy


class Graph(Protocol):
    def project(self, state: dict[str, Any], /) -> tuple[dict[str, Any], set[str]]: ...


class Closing(Protocol):
    def trimmed(self, state: dict[str, Any], /) -> tuple[dict[str, Any], dict[str, Any]]: ...


GRAPH = cast(Graph, hierarchy)
CLOSING = cast(Closing, ledger_closed)
ORDERS_KEPT = 4
ORDERS: dict[tuple[int, frozenset[str]], tuple[list[Any], list[tuple[int, dict[str, Any]]]]] = {}
ORDERS_LOCK = threading.Lock()

PAGED = ("tasks", "phases", "followups", "alerts", "notifications", "slices", "freezes", "artifacts", "plans")
META_KEPT = ("rev", "updated_at", "created_at", "time_left", "stats_refresh", "seed_error", "warnings", "task_revision")
READS = (
    *(field.name for field in fields(models.Ledger) if field.name != "tasks"),
    "time_left_minutes",
    "closed_at",
    "policy",
    "summary",
    "size",
    *(f"_meta.{key}" for key in (*META_KEPT, "events", "members")),
)
CLOSED_KEPT = ("hidden", "kept", "groups")
EVENTS_KEPT = 150
LIST_PARTS = ("priorities", "questions", "notes", "chat", "artifacts", "artifact_trash", "sources", "plans")
PART_READS = {
    **{name: (name,) for name in LIST_PARTS},
    "marks": ("plans", "phases", "slices", "tasks", "freezes"),
    "phase_status": ("phases", "tasks"),
    "meta": (
        *(key for key in READS if key not in LIST_PARTS or key in ("artifacts", "plans", "priorities", "questions")),
        "tasks",
    ),
}
TASK_STATES = {"pr": 0, "claimed": 1, "open": 2, "blocked": 3}
RANKS = ("urgent", "high", "normal", "low")


def build(parts: dict[str, Any], tasks: list[Any], limits: dict[str, Any]) -> dict[str, Any]:
    state = {**parts, "tasks": tasks}
    meta = meta_part(state, limits)
    kept = {
        key: list_part(key, state) if key in LIST_PARTS and isinstance(value, list) else value
        for key, value in parts.items()
        if key not in PAGED
    }
    return {
        **kept,
        "phase_status": phase_part(state),
        "sections": meta["sections"],
        "_meta": meta["_meta"],
    }


def list_part(name: str, parts: dict[str, Any]) -> list[Any]:
    rows: list[Any] = parts.get(name) or []
    if name != "questions":
        return rows
    view, _ = CLOSING.trimmed({name: rows})
    return view.get(name, rows)


def marks_part(parts: dict[str, Any], holds: tuple[str, bool]) -> dict[str, Any]:
    marks = ports.swarm().freeze.marks(parts, GRAPH.project(parts)[0], *holds)
    return live_marks(marks, parts.get("tasks") or [])


def phase_part(parts: dict[str, Any]) -> dict[str, Any]:
    return ports.swarm().phase_state.status(parts)


def meta_part(parts: dict[str, Any], limits: dict[str, Any]) -> dict[str, Any]:
    _, hidden = CLOSING.trimmed(parts)
    named = referenced(parts)
    closed = {name: counted(entry, named) for name, entry in hidden.items()}
    raw: dict[str, Any] = parts.get("_meta") or {}
    meta = {key: value for key, value in raw.items() if key in META_KEPT}
    meta.update(closed=closed, limits=limits, events=(raw.get("events") or [])[-EVENTS_KEPT:])
    kept = {key: value for key, value in parts.items() if key not in (*PAGED, *LIST_PARTS)}
    sections = {name: section(name, parts.get(name) or []) for name in PAGED}
    return {**kept, "sections": sections, "_meta": meta}


def part(name: str, parts: dict[str, Any], limits: dict[str, Any]) -> Any:
    if name in LIST_PARTS:
        return list_part(name, parts)
    if name == "phase_status":
        return phase_part(parts)
    return meta_part(parts, limits)


def referenced(state: dict[str, Any]) -> set[str]:
    """The row ids the page resolves without holding their rows: task dependencies and priority targets."""
    named: set[str] = set()
    tasks: list[Any] = state.get("tasks") or []
    for row in tasks:
        if is_row(row):
            for key in ("depends_on", "parked_on"):
                items: list[Any] = row.get(key) or []
                named.update(str(item) for item in items)
    priorities: list[Any] = state.get("priorities") or []
    for row in priorities:
        if is_row(row):
            named.add(str(row.get("item")).partition("/")[2])
    return named


def counted(entry: dict[str, Any], named: set[str]) -> dict[str, Any]:
    kept = {key: entry[key] for key in CLOSED_KEPT if key in entry}
    ids: list[Any] = entry.get("ids") or []
    kept["ids"] = [row_id for row_id in ids if row_id in named]
    return kept


def open_rows(name: str, rows: list[Any]) -> list[tuple[int, dict[str, Any]]]:
    return [
        (at, row) for at, row in enumerate(rows) if is_row(row) and not row.get("deleted") and not closed(name, row)
    ]


def is_row(value: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict)


def view_rows(name: str, rows: list[Any], frozen: set[str]) -> list[tuple[int, dict[str, Any]]]:
    """The page rows of one collection in page order; the task order is held per stored task rows object and frozen
    set, so open first page reads at one generation order the tasks once."""
    if name != "tasks":
        return kept_rows(name, rows)
    key = (id(rows), frozenset(frozen))
    with ORDERS_LOCK:
        held = ORDERS.get(key)
    if held is not None and held[0] is rows:
        return held[1]
    built = ordered_view(name, rows, frozen)
    with ORDERS_LOCK:
        ORDERS.pop(key, None)
        ORDERS[key] = (rows, built)
        while len(ORDERS) > ORDERS_KEPT:
            del ORDERS[next(iter(ORDERS))]
    return built


def kept_rows(name: str, rows: list[Any]) -> list[tuple[int, dict[str, Any]]]:
    shown = [(at, row) for at, row in enumerate(rows) if is_row(row)]
    ended = [at for at, row in shown if closed(name, row)]
    dropped = set(ended[: len(ended) - ledger_closed.KEPT])
    return [(at, row) for at, row in shown if at not in dropped]


def ordered_view(name: str, rows: list[Any], frozen: set[str]) -> list[tuple[int, dict[str, Any]]]:
    kept = kept_rows(name, rows)
    if name != "tasks":
        return kept
    ending = [(at, row) for at, row in kept if closed(name, row)]
    return ending + page_order([(at, row) for at, row in kept if not closed(name, row)], frozen)


def live_marks(marks: dict[str, Any], tasks: list[Any]) -> dict[str, Any]:
    """``marks`` with every frozen or held node dropped once its task is closed beyond the page's own
    ``view_rows`` window, so the reply drops nothing the page still shows."""
    visible = {f"tasks/{row.get('id')}" for _, row in view_rows("tasks", tasks, set())}
    every = {f"tasks/{row.get('id')}" for row in tasks if is_row(row)}
    gone = every - visible
    return {key: [node for node in nodes if node not in gone] for key, nodes in marks.items()}


def closed(name: str, row: dict[str, Any]) -> bool:
    return name in ledger_closed.COLLECTIONS and ledger_closed.closed(name, row)


def state_of(name: str, row: dict[str, Any]) -> str:
    if row.get("out_of_scope"):
        return "out"
    return (row.get("state") or "open") if name == "tasks" else "open"


def section(name: str, rows: list[Any]) -> dict[str, Any]:
    states: dict[str, int] = {}
    found = open_rows(name, rows)
    for _, row in found:
        state = state_of(name, row)
        states[state] = states.get(state, 0) + 1
    return {"open": len(found), "states": states}


def page_order(rows: list[tuple[int, dict[str, Any]]], frozen: set[str]) -> list[tuple[int, dict[str, Any]]]:
    def key(pair: tuple[int, dict[str, Any]]) -> tuple[bool, int, int, int]:
        at, row = pair
        rank = row.get("rank") if row.get("rank") in RANKS else "normal"
        held = f"tasks/{row.get('id')}" in frozen
        return held, TASK_STATES.get(row.get("state") or "open", len(TASK_STATES)), RANKS.index(rank), at

    return sorted(rows, key=key)
