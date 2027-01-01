"""A claim shaped task update written on its task's own stored rows."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial as bound
from typing import Any

from scripts.swarm_ledger import (
    ledger_priorities,
    request_metrics,
)

from . import mutation, outbox, refresh
from .entry import thawed
from .events import append_events, trim_events  # pyright: ignore[reportUnknownVariableType]
from .rows import (
    FIELDS,
    RESOURCES,
    TABLES,
    assemble,  # pyright: ignore[reportUnknownVariableType]
    diff,  # pyright: ignore[reportUnknownVariableType]
    encode,
    write_rows,  # pyright: ignore[reportUnknownVariableType]
)
from .rows import children as contained
from .sqlite import (
    CHANGES_KEPT,
    ROOT,
    UPDATE,
    Missing,
    partial_rows,  # pyright: ignore[reportUnknownVariableType]
    scope,  # pyright: ignore[reportUnknownVariableType]
    stored_generation,
    without_events,  # pyright: ignore[reportUnknownVariableType]
)

Doc = dict[str, Any]
Row = tuple[Any, ...]
Rows = dict[str, Row]
Parts = tuple[list[Any], ...]
META = (
    "rev",
    "task_revision",
    "updated_at",
    "warnings",
    "api_operations",
    "events_ack",
    "events_trimmed",
    "created_at",
)
BULK: Parts = (["alerts"], ["_meta", "api_operations"])
STAMPED = ("claim_generation", "repository_branches")
REQUIRED = (
    ("alerts",),
    ("priorities",),
    ("notifications",),
    ("_meta", "members"),
    ("_meta", "events"),
    ("_meta", "priorities_dismissed"),
)
UNSETTLED = ("done", "blocked")
SUMMARY = "SELECT summary FROM ledgers WHERE slug=?"
EVENTS: str = encode(["_meta", "events"])
UNTHREADED = (FIELDS, RESOURCES)
CHILDREN = "SELECT COUNT(*) FROM {table} WHERE slug=? AND parent=? AND path<>?"
ROWS = "SELECT path, parent, key, position, kind, value FROM {table} WHERE slug=? AND path IN ({marks})"
REPLACED = "narrow task write replaced a partly read container"


@dataclass(frozen=True)
class Written:
    """A narrow write's answer: the touched task row as stored, the rejected op ids and the partial state it wrote."""

    task: Doc
    rejected: list[str]
    state: Doc


def task_parts(task_id: str) -> list[Any]:
    return ["tasks", ["id", task_id, 0]]


def keys(task_id: str, fields: Doc) -> Parts:
    stamps = [["_meta", "stamps", f"tasks/{task_id}/{field}"] for field in (*fields, *STAMPED)]
    return (
        task_parts(task_id),
        ["alerts"],
        ["size"],
        *(["_meta", key] for key in META),
        *stamps,
    )


def stored_at(connection: Any, slug: str, paths: list[str]) -> Rows:
    found: Rows = {}
    for start in range(0, len(paths), refresh.CHUNK):
        chunk = paths[start : start + refresh.CHUNK]
        marks = ",".join("?" * len(chunk))
        for table in TABLES:
            for path, parent, key, position, kind, value in connection.execute(
                ROWS.format(table=table, marks=marks), (slug, *chunk)
            ):
                found[path] = (table, parent, key, position, kind, value)
    return found


def children(connection: Any, slug: str, parent: str) -> int:
    counts = (connection.execute(CHILDREN.format(table=table), (slug, parent, EVENTS)).fetchone() for table in TABLES)
    return sum(count for (count,) in counts)


def row_of(state: Doc, task_id: str) -> Doc | None:
    tasks: list[Doc] = state.get("tasks") or []
    return next((task for task in tasks if task.get("id") == task_id), None)


def lines(task: Doc) -> Doc:
    return ledger_priorities.wanted({"tasks": [task], "phases": []})  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def admitted(connection: Any, slug: str, state: Doc, task: Doc, op: Doc) -> bool:
    meta: Doc = state["_meta"]
    if task.get("done") is True or task.get("state") in UNSETTLED or not meta.get("created_at"):
        return False
    if "stamps" not in meta or lines(task) != lines({**task, **op["fields"]}):
        return False
    required = [encode(list(parts)) for parts in REQUIRED]
    return len(stored_at(connection, slug, required)) == len(required)


def partial_containers(parts: Parts) -> set[str]:
    read = {encode(key) for key in parts}
    found: set[str] = set()
    for key in parts:
        ancestors: list[str] = scope(key)[0]  # pyright: ignore[reportUnknownVariableType]
        found.update(path for path in ancestors if path not in read)
    return found


def placed(connection: Any, slug: str, rows: Rows, after: Rows, partial: set[str]) -> Rows:
    if any(path in partial for path in after):
        raise RuntimeError(REPLACED)
    known = {**stored_at(connection, slug, [path for path in after if path not in rows]), **rows}
    counts: dict[str, int] = {}
    found: Rows = {}
    for path, row in after.items():
        table, parent, key, position, kind, value = row
        if parent in partial:
            if path in known:
                key, position = known[path][2], known[path][3]
            else:
                if parent not in counts:
                    counts[parent] = children(connection, slug, parent)
                position = counts[parent]
                counts[parent] += 1
        found[path] = (table, parent, key, position, kind, value)
    return found


def read(connection: Any, slug: str, parts: Parts, tables: tuple[str, ...] = TABLES) -> Rows:
    rows: Rows = partial_rows(connection, slug, parts, tables)  # pyright: ignore[reportUnknownVariableType]
    return rows


@dataclass(frozen=True)
class Bulk:
    """The stored rows of the BULK parts at one generation, and by path each alert and operation record they hold."""

    generation: int
    rows: Rows
    built: Doc


def bulk(connection: Any, slug: str) -> Bulk:
    """The BULK parts as the open read transaction sees them, for one claim to take under the lock."""
    generation = stored_generation(connection, slug)
    rows = read(connection, slug, BULK)
    state: Doc = assemble(rows)  # pyright: ignore[reportAssignmentType]
    held = (state.get("alerts"), state.get("_meta", {}).get("api_operations"))
    built: Doc = {}
    for parts, value in zip(BULK, held):
        for child, path, *_ in contained(value, parts, FIELDS):
            if rows[encode(path)][4] != "value":
                built[encode(path)] = child
    above = partial_containers(BULK)
    return Bulk(generation, {path: row for path, row in rows.items() if path not in above}, built)


def caught_up(connection: Any, slug: str, held: Bulk) -> Bulk | None:
    """held as the open write transaction sees it, with only the rows written since read again; None when the change
    log does not tell them or names more rows than held keeps."""
    generation = stored_generation(connection, slug)
    if generation == held.generation:
        return held
    if generation < held.generation:
        return None
    changed = refresh.changed_paths(connection, slug, held.generation, generation, CHANGES_KEPT)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if changed is None:
        return None
    near: set[str] = {path for parts in BULK for path in refresh.beneath(changed, encode(parts))}  # pyright: ignore[reportUnknownArgumentType]
    if len(near) > len(held.rows):
        return None
    rows = {path: row for path, row in held.rows.items() if path not in near}
    rows.update(stored_at(connection, slug, sorted(near)))
    stale: set[str] = refresh.touched(near)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return Bulk(generation, rows, {path: child for path, child in held.built.items() if path not in stale})


def opened(connection: Any, slug: str, own: Parts, ahead: Bulk | None) -> tuple[Rows, Callable[[Rows], Any]]:
    """The stored rows at own and how to assemble them, the BULK parts taken from what was read ahead of the lock."""
    held = None if ahead is None else caught_up(connection, slug, ahead)
    if held is None:
        return read(connection, slug, own), assemble  # pyright: ignore[reportUnknownVariableType]
    light = tuple(parts for parts in own if parts not in BULK)
    return {**held.rows, **read(connection, slug, light)}, bound(assemble, built=held.built)  # pyright: ignore[reportReturnType]


def beside(connection: Any, slug: str, rows: Rows, parts: Parts) -> Doc:
    """The items at parts without their comment threads, their stored rows added to rows."""
    found = read(connection, slug, parts, UNTHREADED)
    rows.update(found)
    state: Doc = assemble(found)  # pyright: ignore[reportAssignmentType]
    return state


def claim_context(connection: Any, slug: str, rows: Rows, task: Doc) -> Parts:
    from . import hierarchy

    extra: list[list[Any]] = [["freezes"]]
    roots = [task]
    if task.get("merged_into"):
        parts = task_parts(task["merged_into"])
        extra.append(parts)
        roots += beside(connection, slug, rows, (parts,)).get("tasks", [])
    seen: set[str] = set()
    for root in roots:
        parent = hierarchy.parent("tasks", root)  # pyright: ignore[reportUnknownMemberType]
        for _ in range(hierarchy.CHAIN):
            if not parent or parent in seen:
                break
            seen.add(parent)
            collection, item_id = parent.split("/", 1)  # pragma: no mutate
            parts = [collection, ["id", item_id, 0]]
            extra.append(parts)
            node = next(iter(beside(connection, slug, rows, (parts,)).get(collection, [])), None)
            parent = hierarchy.parent(collection, node) if node is not None else None  # pyright: ignore[reportUnknownMemberType]
    rows.update(read(connection, slug, (["freezes"],)))
    return tuple(extra)


def update(
    repository: Any, connection: Any, slug: str, op: Doc, gate: Any, ahead: Bulk | None = None
) -> Written | None:
    with request_metrics.step("row_reads"):
        task_id: str = op["item"].split("/")[1]
        parts = own = keys(task_id, op["fields"])
        rows, whole = opened(connection, slug, own, ahead)
        if ROOT not in rows:
            raise Missing(slug)
        state = whole(rows)
        task = row_of(state, task_id)
        if task is None or not admitted(connection, slug, state, task, op):
            return None
        response_keys = tuple(state)
        if op["fields"].get("claimed_by") or op["fields"].get("state") == "claimed" != task.get("state"):
            parts = (*parts, *claim_context(connection, slug, rows, task))
        dependencies: list[str] = [*(task.get("depends_on") or []), *(task.get("parked_on") or [])]
        named = tuple(task_parts(name) for name in dependencies)
        if named:
            parts = (*parts, *named)
            rows.update(read(connection, slug, named, UNTHREADED))
        if parts is not own:
            state = whole(rows)
        before: Doc = thawed(state)  # pyright: ignore[reportAssignmentType]
    with request_metrics.step("event_load"):
        state["_meta"]["events"] = repository.event_log(connection, slug)
    with request_metrics.step("mutation_apply"):
        rejected, ctx = mutation.narrow(slug, state, repository.domain, op, gate)
    persist(repository, connection, slug, (rows, partial_containers(parts)), (before, state), ctx)
    written = row_of(state, task_id)
    response = {key: state[key] for key in response_keys}
    response["tasks"] = [row for row in state["tasks"] if row["id"] in (task_id, *dependencies)]
    state.clear()
    state.update(response)
    return Written({} if written is None else written, rejected, state)


def persist(
    repository: Any, connection: Any, slug: str, stored_rows: tuple[Rows, set[str]], states: tuple[Doc, Doc], ctx: Any
) -> None:
    rows, partial = stored_rows
    before, state = states
    meta: Doc = state["_meta"]
    previous: Doc = before["_meta"]
    meta["task_revision"] = (
        meta["rev"] if state.get("tasks") != before.get("tasks") else previous.get("task_revision", previous["rev"])
    )
    with request_metrics.step("writer_check"):
        repository.admit(connection, state)
    with request_metrics.step("diff"):
        unlogged: tuple[Doc, Doc] = (without_events(before), without_events(state))  # pyright: ignore[reportUnknownVariableType]
        old, new = diff(*unlogged)  # pyright: ignore[reportUnknownVariableType]
    with request_metrics.step("placing"):
        after = placed(connection, slug, rows, new, partial)  # pyright: ignore[reportUnknownArgumentType]
    with request_metrics.step("row_writes"):
        replaced = {path: rows[path] for path in old if path in rows}  # pyright: ignore[reportUnknownVariableType]
        paths: list[str] = write_rows(connection, slug, replaced, after)  # pyright: ignore[reportUnknownVariableType]
    events: list[Doc] = ctx.events if ctx.changed else []
    kept = len(meta["events"])
    with request_metrics.step("event_append"):
        append_events(connection, slug, events, kept)
        if not events:
            trim_events(connection, slug, kept)
    with request_metrics.step("outbox_write"):
        outbox.write(connection, slug, meta["rev"], before, state)  # pyright: ignore[reportUnknownMemberType]
    with request_metrics.step("generation_read"):
        generation = stored_generation(connection, slug) + 1
    with request_metrics.step("refresh_record"):
        refresh.record(connection, slug, generation, paths, CHANGES_KEPT)  # pyright: ignore[reportUnknownMemberType]
    with request_metrics.step("summary_read"):
        stored: Doc = json.loads(connection.execute(SUMMARY, (slug,)).fetchone()[0])
    summary: Doc = {**stored, "updated_at": meta.get("updated_at")}
    with request_metrics.step("ledger_update"):
        connection.execute(UPDATE, (meta["rev"], generation, encode(summary), repository.domain.now_ms(), slug))
