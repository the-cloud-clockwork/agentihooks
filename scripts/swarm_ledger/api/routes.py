import bisect
import functools
import json
import logging
import operator
import os
import re
import time
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlsplit
from weakref import WeakKeyDictionary

from scripts.swarm_ledger import heap_snapshot, ledger_closed, ledger_swarm_lane, models, ports, request_metrics

from ..ledger_tasks import TaskUpdateRefusal
from ..repository import hierarchy, live_rows, refresh
from ..repository.fragments import Fragment, exported, members
from ..repository.rows import children, encode
from . import resources, schemas, summary, task_list
from .errors import APIError
from .services import Services

WORKSPACE_RE = re.compile(r"tasks/[\w.-]+/workspace")
FILE_RE = re.compile(r"files/(media|artifacts)/[\w.-]+")
CONTEXT_RE = re.compile(r"swarm/context/[\w.-]+/[\w.:-]+")
PAGED_READ = "agentihooks api --slug {slug} get focus/{target}/tasks"
ORDERS_TOO_LARGE = "The open orders pass the reply limit: read the tasks of one order with " + PAGED_READ
FOCUS_TOO_LARGE = (
    "The focus records pass the reply limit: list them with agentihooks api --slug {slug} get freezes "
    "and read the tasks of one with " + PAGED_READ
)
TARGET_TOO_LARGE = "The tasks under {target} pass the reply limit: read them with " + PAGED_READ
OPEN_ONLY = "State open pages the open rows of a paged section with offset and limit"
EXPORT_PATHS = ("export", "swarm/export")
FIX_PHASES: WeakKeyDictionary[Callable[[], object], dict[str, str]] = WeakKeyDictionary()


def body(handler: object, services: Services) -> dict:
    if handler.headers.get_content_type() != "application/json":
        raise APIError(415, "content_type", "Content-Type must be application/json")
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= services.policy.max_body:
            raise ValueError
        return services.ledger.core.loads(handler.rfile.read(length))
    except ValueError:
        raise APIError(400, "schema_invalid", "Request body must be a bounded JSON object") from None


def dispatch(handler: object, services: Services) -> dict | str | None:
    if handler.headers.get("Host") not in services.policy.allowed_hosts:
        raise APIError(403, "forbidden", "Host not allowed")
    origin = handler.headers.get("Origin")
    if origin is not None and origin not in services.policy.allowed_origins:
        raise APIError(403, "forbidden", "Origin not allowed")
    parts = urlsplit(handler.path).path.removeprefix("/api/v1/").split("/")
    if parts[0] != "ledgers" or len(parts) == 1:
        return global_resource(handler, services, parts)
    slug, path = parts[1], "/".join(parts[2:]) or "metadata"
    if not services.ledger.core.SLUG_RE.fullmatch(slug) or not handler.exists(slug):
        raise APIError(404, "ledger_missing", "No such ledger")
    if path == "agent-token" and handler.command == "POST":
        return agent_token(handler, services, slug)
    if handler.command == "GET" and FILE_RE.fullmatch(path):
        _, kind, name = path.split("/")
        media = services.media
        return handler.send_media(slug, name, media.artifact_store if kind == "artifacts" else media.media_store)
    principal = services.ledger.authority.caller(handler.headers, services.repository.token(slug), slug)
    if principal is None and services.ledger.authority.controller(handler.headers.get("X-Controller-Credential")):
        principal = ""
    if principal is None:
        raise APIError(403, "forbidden", "Missing or wrong ledger credential")
    if handler.command == "GET":
        return ledger_get(handler, services, slug, path)
    return ledger_operation(handler, services, slug, path, principal)


def task_scoped(path: str, query: dict[str, Any]) -> dict[str, Any]:
    """The query, refused when it names a task on any read but a plain freezes read."""
    if "task" in query and (path != "freezes" or query.keys() - {"task"}):
        raise APIError(400, "schema_invalid", "Only a plain freezes read takes task")
    return query


def ledger_get(handler: object, services: Services, slug: str, path: str) -> dict | None:
    if path.startswith("diagnostics/"):
        from .diagnostics import read

        if urlsplit(handler.path).query or not re.fullmatch(r"diagnostics/store/[^/]+/[^/]+", path):
            raise APIError(400, "schema_invalid", "Invalid diagnostic read")
        _, _, bucket, key = path.split("/")
        return read(slug, bucket, key)
    query: dict[str, Any] = task_scoped(path, pagination(handler.path))
    if path.startswith("sections/"):
        return section_read(services, slug, path.removeprefix("sections/"), query)
    if query.get("state") == "open":
        if path not in summary.PAGED or query.keys() & {"q", "cursor"}:
            raise APIError(400, "schema_invalid", OPEN_ONLY)
    elif ("state" in query or "offset" in query or "q" in query) and path not in ledger_closed.COLLECTIONS:
        raise APIError(400, "schema_invalid", resources.DONE_ONLY)
    if "targets" in query and (path != "tasks" or query.keys() & {"state", "offset", "q", "cursor", "limit"}):
        raise APIError(400, "schema_invalid", "Only a plain tasks read takes targets")
    if query.keys() & set(task_list.SELECTION) and not task_list.selection(path, query):  # pyright: ignore[reportUnknownArgumentType]
        raise APIError(400, "schema_invalid", task_list.SELECTION_ONLY)
    if path == "events" and handler.headers.get("Accept") == "text/event-stream":
        return events(handler, services, slug)
    if path == "swarm/models":
        catalog = services.swarm.models()
        return {"data": catalog, "revision": resources.revision(catalog)}
    if CONTEXT_RE.fullmatch(unquote(path)):
        return context_evidence(services, slug, *unquote(path).split("/")[2:])
    if path == "swarm" or path.startswith("swarm/"):
        return swarm_read(services, slug, path, query)
    if WORKSPACE_RE.fullmatch(path):
        return workspace(services, slug, path.split("/")[1])
    return ledger_read(services, slug, path, query)


def ledger_read(services: Services, slug: str, path: str, query: dict[str, Any]) -> dict[str, Any]:
    if path.split("/")[0] == "hierarchy":
        return resources.hierarchy_read(services.repository, slug, path, query)
    if path == "freezes" and "task" in query:
        return freezes_covering(services, slug, query["task"])
    if path.split("/")[0] == "focus":
        paged = focus_tasks(services, slug, path, query)
        return focus_read(services, slug, path) if paged is None else paged
    if path == "orders":
        return orders_read(services, slug)
    if path == "summary":
        data = services.ledger.summary(slug)
        return {"data": data, "revision": resources.revision(data)}
    if path == "life":
        data = services.ledger.life(slug)
        return {"data": data, "revision": resources.revision(data)}
    if path == "heap":
        data = heap_snapshot.read()
        return {"data": data, "revision": resources.revision(data)}
    state: object = query.get("state")
    if state == "open":
        return open_read(services, slug, path, query)
    if state == "done":
        rows = task_list.rows(services.repository, slug)[2] if path == "tasks" else collection(services, slug, path)
        return resources.closed_page({path: rows}, path, query)
    if path == "tasks" and not query.keys() & {"state", "offset", "q"}:
        return task_list.read(services.repository, slug, query)
    keys = own_rows(path)
    if keys and query.keys() <= {"limit", "cursor"}:
        return resources.read(services.repository.read(slug, *keys), path, query)
    entry = services.repository.current(slug)
    return resources.read(entry.state, path, query, entry.views)


def freezes_covering(services: Services, slug: str, task: str) -> dict[str, Any]:
    """The focus records whose target covers one task: a node on its chain or a lane or kind selector
    matching it, in one reply instead of the whole freezes collection."""
    state: dict[str, Any] = services.repository.current(slug).state
    tasks: list[dict[str, Any]] = state.get("tasks") or []
    found = next((row for row in tasks if row.get("id") == task), None)
    if found is None:
        raise APIError(404, "resource_missing", "No such task")
    graph: dict[str, Any] = hierarchy.project(state)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    chain = live_rows.ancestry(found, graph)
    records: list[dict[str, Any]] = state.get("freezes") or []
    data = [row for row in records if live_rows.covers(row["target"], found, chain)]
    return {"data": data, "revision": resources.revision(data)}


def open_read(services: Services, slug: str, path: str, query: dict[str, Any]) -> dict[str, Any]:
    if path not in ("plans", "phases", "slices", "tasks"):
        return resources.open_page(summary.view_rows(path, collection(services, slug, path)), query)
    rows: list[Any] = (
        task_list.rows(services.repository, slug)[2] if path == "tasks" else collection(services, slug, path)
    )
    marks: dict[str, Any] = services.ledger.section(slug, "marks")
    held = set(marks.get("held") or [])
    ordered = summary.view_rows(path, rows)
    start: int = query.get("offset", 0)
    stop: int = start + query.get("limit", resources.OPEN_LIMIT)
    shown = ordered[start:stop]
    lanes = row_lanes(shown, rows, collection(services, slug, "phases")) if path == "tasks" else {}

    def marked(row: dict[str, Any]) -> dict[str, Any]:
        found = {"held": f"{path}/{row.get('id')}" in held}
        return {**row, "marks": {**found, "lane": lanes[row["id"]]} if lanes else found}

    window = [(at, marked(row)) for at, row in shown]
    return resources.open_page([*ordered[:start], *window, *ordered[stop:]], query)


def row_lanes(window: list[tuple[int, dict[str, Any]]], tasks: list[Any], phases: list[Any]) -> dict[str, int]:
    """The swarm lane of each task of a page window by its id, read from every task and phase of the ledger, so a row
    shows the lane of a phase the page has not loaded."""
    return ledger_swarm_lane.effective_all((row for _, row in window), {"tasks": tasks, "phases": phases})


def section_read(services: Services, slug: str, name: str, query: dict[str, Any]) -> dict[str, Any]:
    if name not in summary.PART_READS:
        raise APIError(404, "resource_missing", "No such ledger section")
    allowed: set[str] = {"offset", "limit"} if name in (*summary.LIST_PARTS, "marks") else set()
    if query.keys() - allowed:
        raise APIError(400, "schema_invalid", "Only list sections take offset and limit")
    try:
        data = services.ledger.section(slug, name)
    except Exception as exc:
        raise APIError(503, "section_unavailable", f"Section {name} could not be read") from exc
    if name == "marks":
        return resources.marks_page(data, query)
    if name in summary.LIST_PARTS:
        return resources.section_page(data, query)
    return {"data": data, "revision": resources.revision(data)}


def swarm_read(services: Services, slug: str, path: str, query: dict[str, Any]) -> dict[str, Any]:
    if path == "swarm":
        return resources.swarm_read(services.swarm.status(slug), path, query)
    name = path.removeprefix("swarm/")
    try:
        status = services.swarm.part(slug, name)
    except Exception as exc:
        raise APIError(503, "section_unavailable", f"Section {name} could not be read") from exc
    return resources.swarm_read(status, path, query)


def collection(services: Services, slug: str, path: str) -> list[Any]:
    return refresh.read_kept(services.repository, slug, path).get(path) or []


def focus_read(services: Services, slug: str, path: str) -> dict[str, Any]:
    """Every focus record, or one target, with the claim gate verdict on each task under it."""

    def read(state: dict[str, Any], fix: str) -> Any:
        return ports.swarm().focus_check.read(state, path, fix, int(time.time() * 1000), slug)

    listed = path == "focus"
    target = "<target>" if listed else path.removeprefix("focus/")
    too_large = (FOCUS_TOO_LARGE if listed else TARGET_TOO_LARGE).format(slug=slug, target=target)
    return judged_reply(services, slug, read, listed, too_large)


def focus_tasks(services: Services, slug: str, path: str, query: dict[str, Any]) -> dict[str, Any] | None:
    """The tasks under one focus target that are not done, in pages, at ``focus/<target>/tasks``: the rows, their
    revision and the cursor every collection pages by. None for a path that names no such list."""
    focus_check = ports.swarm().focus_check
    if not path.endswith(focus_check.TASKS):
        return None
    state: dict[str, Any] = services.repository.current(slug).state
    rows: list[dict[str, Any]] | None = focus_check.task_rows(state, path, fix_phase(services, slug), slug)
    if rows is None:
        return None
    revision = resources.revision(rows)
    return resources.page(rows, revision, query)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def orders_read(services: Services, slug: str) -> dict[str, Any]:
    """Every open operator order with the claim gate verdict on each unfinished task under it."""
    too_large = ORDERS_TOO_LARGE.format(slug=slug, target="<item>")

    def read(state: dict[str, Any], fix: str) -> Any:
        return ports.swarm().order_check.read(state, fix, slug)

    return judged_reply(services, slug, read, True, too_large)


def judged_reply(
    services: Services, slug: str, read: Callable[[dict[str, Any], str], Any], listed: bool, too_large: str
) -> dict[str, Any]:
    """The reply of a read that judges the ledger state under the swarm's fix phase: its data and their revision,
    an empty cursor when it lists, held to the reply limit under the read's own message, which names the read that
    fits. A read that finds no target answers 404."""
    state: dict[str, Any] = services.repository.current(slug).state
    found = read(state, fix_phase(services, slug))
    if found is None:
        raise APIError(404, "resource_missing", "No such target")
    reply: dict[str, Any] = {"data": found, "revision": resources.revision(found)}
    if listed:
        reply["next_cursor"] = None
    return resources.bounded(reply, too_large)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def fix_phase(services: Services, slug: str) -> str:
    """The doctor fix phase of the ledger's swarm, empty when the swarm store cannot name one. A swarm keeps the
    template it was created with, so the store is asked once for each swarm and again only after a failed read."""
    from scripts.storage.errors import StoreError

    swarm = ports.swarm()
    kept = FIX_PHASES.setdefault(services.swarm.store, {})
    if slug not in kept:
        try:
            store: Any = services.swarm.store()
            kept[slug] = swarm.freeze.fix_phase(store.config(slug))
        except (swarm.store.SwarmError, StoreError, ValueError, OSError):
            return ""
    return kept[slug]


def record_path(path: str) -> bool:
    """Whether path names one record of a record collection, such as `tasks/t1`, which reads its own rows alone."""
    parts = path.split("/")
    return len(parts) == 2 and parts[0] in models.RECORD_COLLECTIONS and bool(parts[1])


def export_path(path: str) -> bool:
    """Whether ``path``, a resource path relative to its ledger with or without a query, names an export."""
    return urlsplit(path).path in EXPORT_PATHS


def ledger_resource(url: str) -> str:
    """The resource path of a ledger API URL relative to its ledger, without the query."""
    return urlsplit(url).path.removeprefix("/api/v1/ledgers/").partition("/")[2]


def own_rows(path: str) -> tuple[str, ...]:
    """The stored parts a read of path needs when it needs only some of the ledger, else none."""
    record, _, thread = path.rpartition("/")
    if record_path(path):
        return (path,)
    if record_path(record) and thread in models.THREADS.get(record.split("/")[0], ()):
        return (record,)
    if path == "members":
        return ("_meta.members",)
    if path == "metadata":
        return resources.METADATA_KEYS
    return ()


def context_evidence(services: Services, slug: str, task: str, ref: str) -> dict:
    context_view = ports.swarm().context_view
    if not context_view.enabled(os.environ):
        raise APIError(404, "resource_missing", context_view.OFF)
    try:
        return {"data": context_view.expand(services.swarm.store(), slug, task, ref)}
    except context_view.Refused as refused:
        raise APIError(refused.status, refused.reason, str(refused)) from None


def agent_token(handler: object, services: Services, slug: str) -> dict:
    agent = handler.headers.get("X-Ledger-Agent")
    if not agent:
        raise APIError(403, "forbidden", "An agent token names its agent in X-Ledger-Agent")
    member = services.ledger.authority.hive_member(handler.headers.get("X-Hive-Credential"))
    if member is None:
        raise APIError(403, "forbidden", "Missing or wrong hive credential")
    if not services.ledger.authority.hive_agent(member, slug, agent):
        raise APIError(403, "forbidden", "Agent is not placed on this member's hive")
    try:
        token = services.ledger.authority.hive_agent_token(member, slug, agent)
    except ports.hive().auth.HiveError as exc:
        raise APIError(403, "forbidden", str(exc)) from exc
    return {"data": {"agent": agent, "token": token}}


def events(handler: object, services: Services, slug: str) -> None:
    from scripts.swarm_ledger.events import Expired, stream

    try:
        return stream.serve(handler, services.ledger.hub, slug, lambda: services.ledger.stream_resources(slug))
    except Expired:
        raise APIError(410, "cursor_expired", "Cursor no longer retained; reconnect without it to reload") from None


def workspace(services: Services, slug: str, task_id: str) -> dict:
    try:
        tails = services.ledger.workspace_tails(slug, task_id)
    except ValueError:
        raise APIError(404, "resource_missing", "No such task work folder") from None
    return {"data": tails, "revision": resources.revision(tails)}


def global_read(services: Services, name: str) -> dict:
    if name == "tips":
        from scripts.swarm_ledger import page_tips

        return {"data": page_tips.values()}
    if name == "fresh-checks":
        return {"data": sorted(ports.swarm().fresh_proof.CHECKS)}
    from . import monitor

    return monitor.route(services)


LISTS = {"ledgers": "home_summaries", "archive": "archive_summaries", "bin": "bin_summaries"}


def global_resource(handler: object, services: Services, parts: list) -> dict:
    from . import admin, routing

    if parts[0] == "migrations":
        from scripts.swarm_ledger.storage_migration import hosted

        return hosted.route(handler, services, parts)
    if parts == ["routing", "settings"]:
        return routing.settings(handler, services, body)
    if parts[0] == "hives":
        from . import hives

        return hives.route(handler, services, parts, body)
    if parts in (["tips"], ["monitor"], ["fresh-checks"]) and handler.command == "GET":
        return global_read(services, parts[0])
    if parts == ["layout"]:
        return admin.layout(handler, services, None if handler.command == "GET" else body(handler, services))
    if handler.command == "GET" and parts[0] in LISTS:
        rows = getattr(services.ledger, LISTS[parts[0]])()
        if len(parts) == 2:
            item = next((row for row in rows if row["slug"] == parts[1]), None)
            if item is None:
                raise APIError(404, "resource_missing", "No such summary")
            return {"data": item, "revision": resources.revision(item)}
        if len(parts) == 1:
            return resources.page(rows, resources.revision(rows), pagination(handler.path))
    if parts == ["bin", "actions"] and handler.command == "POST":
        return admin.bin_action(handler, services, body(handler, services))
    if parts[0] == "proof-ledgers" and handler.command == "POST":
        from . import proofs

        return proofs.route(handler, services, parts, body)
    raise APIError(404, "resource_missing", "No such resource")


def ledger_operation(handler: object, services: Services, slug: str, path: str, principal: str) -> dict | str | None:
    from . import admin, mutations

    if handler.command not in ("POST", "PUT"):
        raise APIError(405, "method_not_allowed", "Use a resource operation")
    if path in ("uploads/media", "uploads/artifacts"):
        return admin.upload(handler, services, slug, path)
    if handler.command == "PUT" and path in PAGE_WRITES:
        return getattr(handler, PAGE_WRITES[path])(slug)
    payload = body(handler, services)
    if path == "lifecycle/actions":
        return admin.lifecycle(services, principal, slug, payload)
    if path == "swarm/actions":
        return admin.control(services, slug, principal, payload)
    if export_path(path):
        return export(handler, services, slug, path, payload)
    if path == "operations":
        request_metrics.detailed(operation_kinds(cast(dict[str, Any], payload)))
        return mutations.apply(services, slug, principal, payload, mutations.writer(handler.headers))
    raise APIError(404, "resource_missing", "No such operation resource")


def operation_kinds(payload: dict[str, Any]) -> str:
    """The distinct operation kinds one operations write carries, sorted and joined by plus, such as ``add+set``."""
    ops: object = payload.get("ops")
    items: list[object] = list(cast(list[object], ops)) if isinstance(ops, list) else []
    kinds = {str(cast(dict[str, object], op).get("op")) for op in items if isinstance(op, dict)}
    return "+".join(sorted(kinds))


PAGE_WRITES = {"saves": "put_ledger", "swarm/controls": "put_swarm"}


def export(handler: object, services: Services, slug: str, path: str, payload: dict[str, Any]) -> dict | None:
    if path == "export":
        request_metrics.detailed(export_shape(handler, payload))
    if path == "export" and isinstance(payload, dict) and "since" in payload:
        schemas.validate(SINCE_SCHEMA, payload)
        parts = tuple(sorted(payload.get("parts", ())))
        changes = functools.partial(export_changes, events_after=payload.get("events_after"))
        generation, body = services.repository.export_since(
            slug, payload["since"], export_text, changes, parts, scope_of(payload)
        )
        body = body if isinstance(body, bytes) else body.encode()
        return handler.send_export(b'{"generation":' + str(generation).encode() + b"," + body[1:])
    schemas.validate({"type": "object", "maxProperties": 0}, payload)
    if path == "swarm/export":
        status = services.swarm.status(slug)
        if status is None:
            raise APIError(404, "swarm_missing", "No swarm for this ledger")
        return {"data": status}
    return handler.send_export(services.repository.export_since(slug, 0, export_text, export_changes)[1])


def export_shape(handler: object, payload: object) -> str:
    """The export read's shape and caller, such as ``since parts scoped events by tick``: ``bare`` names a read with
    no since and ``full`` a read since zero, both of which rebuild the whole export, and ``refused`` a body that is
    no object. The caller is the server's request caller cut to one bounded token."""
    from scripts.swarm_ledger import ledger_server

    resolve = cast(Callable[[object], str], ledger_server.request_caller)
    caller = resolve(getattr(handler, "headers", None))
    caller = caller if CALLER.fullmatch(caller) else "-"
    if not isinstance(payload, dict):
        return f"refused by {caller}"
    read = cast(dict[str, Any], payload)
    words = ["bare" if "since" not in read else "since" if read["since"] else "full"]
    words += ["parts"] if read.get("parts") else []
    words += ["scoped"] if "closed" in read or "frozen" in read else []
    words += ["events"] if "events_after" in read else []
    return " ".join([*words, "by", caller])


CALLER = re.compile(r"[A-Za-z0-9@._-]{1,64}")


def scope_of(payload: dict[str, Any]) -> live_rows.Scope | None:
    if "closed" not in payload and "frozen" not in payload:
        return None
    return live_rows.Scope(payload.get("closed", False), payload.get("frozen", False))


SINCE_SCHEMA = {
    "type": "object",
    "properties": {
        "since": {"type": "integer", "minimum": 0},
        "events_after": {"type": "integer"},
        "closed": {"type": "boolean"},
        "frozen": {"type": "boolean"},
        "parts": {
            "type": "array",
            "minItems": 1,
            "uniqueItems": True,
            "items": {"enum": list(schemas.LEDGER_PARTS)},
        },
    },
    "required": ["since"],
    "additionalProperties": False,
}
HIDDEN_META = ("seeds", "api_operations")
HIDDEN_PATHS = [[key] for key in HIDDEN_META]
LIVE_FIELDS = ("frozen", "focus_rank")
META, EVENTS = encode("_meta"), encode("events")
REVISION = operator.itemgetter("rev")


def export_text(fragments: Fragment, parts: tuple[str, ...] = (), answer: live_rows.Answer | None = None) -> bytes:
    """The export of the stored ledger, only its top level parts named in parts when there are any."""
    meta = members({key: part for key, part in fragments.parts["_meta"].parts.items() if key not in HIDDEN_META})
    named: dict[str, Fragment] = fragments.parts  # pyright: ignore[reportAssignmentType]
    body = b",".join(
        encode(key).encode()
        + b":"
        + (
            meta
            if key == "_meta"
            else scoped_rows(part, answer)
            if answer is not None and key == "tasks"
            else exported(part)
        )
        for key, part in named.items()
        if not parts or key in parts
    )
    if answer is not None and (not parts or "tasks" in parts):
        body += b"," + encode(live_rows.FROZEN_IDS).encode() + b":" + encode(answer.frozen_ids).encode()
    return b'{"data":{' + body + b"}}"


def scoped_rows(tasks: Fragment, answer: live_rows.Answer) -> bytes:
    """The encoded rows of answer, each joined from the cached bytes of the stored task it extends."""
    if not isinstance(tasks.parts, tuple):
        return encode(answer.rows).encode()
    items: tuple[Fragment, ...] = tasks.parts  # pyright: ignore[reportUnknownMemberType]
    return b"[" + b",".join(scoped_row(items[index], row) for index, row in zip(answer.sources, answer.rows)) + b"]"


def scoped_row(task: Fragment, row: dict[str, Any]) -> bytes:
    """The encoded row: the cached bytes of task with the live row fields appended, or row encoded afresh when
    task already holds one of those fields."""
    stored = task.value
    if not isinstance(stored, dict) or not stored.keys().isdisjoint(LIVE_FIELDS):
        return encode(row).encode()
    live = b"".join(b"," + encode(key).encode() + b":" + encode(row[key]).encode() for key in LIVE_FIELDS)
    return exported(task)[:-1] + live + b"}"


def change_unit(path: str) -> tuple[str, ...] | None:
    parts = json.loads(path)
    if parts[:1] != ["_meta"]:
        return tuple(encode(part) for part in parts[:2])
    if parts[1:2] in HIDDEN_PATHS:
        return None
    return tuple(encode(part) for part in parts[: 3 if parts[1:2] == ["stamps"] else 2])


def identities(items: list) -> list:
    return [encode(parts[-1]) for _, parts, *_ in children(items, [], None)]


def export_changes(
    state: dict[str, Any],
    paths: set[str],
    parts: tuple[str, ...] = (),
    answer: live_rows.Answer | None = None,
    events_after: int | None = None,
) -> str | None:
    """The export items whose rows changed: dictionary entries set or dropped, and for each list holding a
    changed item its item identities in order with every changed item; only the top level parts named in
    parts when there are any. With events_after, the events newer than that revision and the event count
    stand in for the whole events list."""
    view = {**state, "_meta": {key: item for key, item in state["_meta"].items() if key not in HIDDEN_META}}
    units = {unit for unit in map(change_unit, paths) if unit is not None}
    if events_after is None:
        units.add((META, EVENTS))
    if answer is not None:
        if any(live_rows.reshapes(json.loads(path)) for path in paths):
            return None
        view["tasks"] = answer.rows
    named = {encode(part) for part in parts}
    units = {unit for unit in units if not named or not unit or unit[0] in named}
    if () in units:
        return None
    kept = [unit for unit in units if not any(unit[:depth] in units for depth in range(1, len(unit)))]
    changes: dict[str, Any] = {"set": [], "drop": [], "lists": {}}
    for unit in sorted(kept):
        path, parent = [json.loads(part) for part in unit], view
        for part in path[:-1]:
            parent = parent[part]
        if isinstance(parent, list):
            items = dict(zip(identities(parent), parent))
            touched = changes["lists"].setdefault(path[0], {"order": list(items), "items": {}})
            _, identity = unit
            if identity in items:
                touched["items"][identity] = items[identity]
        elif path[-1] in parent:
            changes["set"].append([path, parent[path[-1]]])
        else:
            changes["drop"].append(path)
    if answer is not None and (not named or encode("tasks") in named):
        changes["set"].append([[live_rows.FROZEN_IDS], answer.frozen_ids])
    if events_after is not None and (not named or META in named) and not units & {(META,), (META, EVENTS)}:
        events_change(changes, view["_meta"].get("events", []), events_after)
    return json.dumps({"changes": changes})


def events_change(changes: dict[str, Any], events: list[dict[str, Any]], after: int) -> None:
    """Add to changes the events newer than revision after with the count of every event held, or the whole
    events list when the newest event older than that tail is not at revision after, so a reader holding an
    event the server no longer has never keeps it."""
    start = bisect.bisect_right(events, after, key=REVISION)
    if start and events[start - 1]["rev"] != after:
        changes["set"].append([["_meta", "events"], events])
        return
    changes["events"] = {"after": after, "tail": events[start:], "count": len(events)}


def handle(handler: object, services: Services) -> None:
    try:
        result = dispatch(handler, services)
        if result is None:
            return None
        if isinstance(result, task_list.Page):
            return handler.send(200, result.text(), "application/json")
        if not export_path(ledger_resource(getattr(handler, "path"))):
            resources.bounded(result)
        status = 200
    except APIError as exc:
        status, result = exc.status, exc.envelope()
    except TaskUpdateRefusal as exc:
        status, result = 409, APIError(409, "operation_refused", f"{exc}; held by {exc.holder}").envelope()
    except (OSError, ValueError):
        logging.getLogger(__name__).exception("Ledger API storage failure")
        status, result = 500, APIError(500, "storage_error", "Resource could not be read or written").envelope()
    encoded = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return handler.send(status, encoded, "application/json")


def pagination(url: str) -> dict:
    parsed = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if any(len(values) != 1 for values in parsed.values()):
        raise APIError(400, "schema_invalid", "Query parameters must be unique")
    query = {key: values[0] for key, values in parsed.items()}
    for key in ("limit", "offset"):
        if key in query:
            try:
                query[key] = int(query[key])
            except ValueError:
                raise APIError(400, "schema_invalid", f"{key.capitalize()} must be an integer") from None
    schemas.validate(schemas.PAGINATION, query)
    return query
