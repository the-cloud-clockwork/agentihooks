import hashlib
import io
import itertools
import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import orjson

from .. import ledger_link, write_parts
from ..repository import live_rows
from ..repository.entry import thawed
from ..repository.rows import children, encode
from . import resources, schemas

Transport = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
RETRIES = 5
BACKOFF = 0.25
READ_AGAIN = ("hierarchy", "focus")
KEPT = None


@contextmanager
def kept_exports() -> Iterator[None]:
    """Keep each ledger's last export while inside, so later snapshots read only what changed since it."""
    global KEPT
    KEPT = {}
    try:
        yield
    finally:
        KEPT = None


def export_file(base: str, slug: str, environ=os.environ) -> Path:
    home = Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "ledger-exports" / f"{hashlib.sha256(f'{base} {slug}'.encode()).hexdigest()[:32]}.json"


def read_export_file(path: Path) -> tuple[int, dict[str, Any]] | None:
    try:
        stored = orjson.loads(path.read_bytes())
        generation, state = stored["generation"], stored["state"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (generation, state) if isinstance(generation, int) and isinstance(state, dict) else None


def write_export_file(path: Path, generation: int, state: dict[str, Any]) -> None:
    partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(orjson.dumps({"generation": generation, "state": state}))
        os.replace(partial, path)
    except OSError:
        partial.unlink(missing_ok=True)


def patched(state: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    for key, touched in changes["lists"].items():
        old = {encode(parts[-1]): child for child, parts, *_ in children(state[key], [], None)}
        state[key] = [touched["items"][item] if item in touched["items"] else old[item] for item in touched["order"]]
    for path, value in changes["set"]:
        located(state, path[:-1])[path[-1]] = value
    for path in changes["drop"]:
        located(state, path[:-1]).pop(path[-1], None)
    if "events" in changes:
        state["_meta"]["events"] = joined(state["_meta"]["events"], changes["events"])
    return state


def located(state: object, path: list) -> object:
    for part in path:
        state = state[part]
    return state


def last_revision(state: dict[str, Any] | None) -> int | None:
    """The revision of the newest event state holds, or None when it holds none."""
    events = (state or {}).get("_meta", {}).get("events")
    return events[-1]["rev"] if events else None


def joined(held: list[dict[str, Any]], events: dict[str, Any]) -> list[dict[str, Any]]:
    """The held events up to revision after with the newer tail appended, keeping the newest count of them;
    KeyError when they do not reach count, so the reader reads the export in full."""
    merged = [event for event in held if event["rev"] <= events["after"]] + events["tail"]
    if len(merged) < events["count"]:
        raise KeyError
    return merged[len(merged) - events["count"] :]


def held_revision(revision: int | None) -> dict[str, int]:
    """The export read field naming the newest event revision the reader holds, empty when it holds none."""
    return {} if revision is None else {"events_after": revision}


class ResourceClient:
    def __init__(self, base: str, credentials: dict, timeout: float = 10, transport: Transport | None = None) -> None:
        self.base = base
        self.credentials = credentials
        self.timeout = timeout
        self.transport = transport

    def request(self, slug: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.transport is not None:
            return self.transport(slug, path, payload)
        request = urllib.request.Request(
            f"{self.base}/api/v1/ledgers/{quote(slug, safe='')}/{path}",
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", **self.credentials},
            method="GET" if payload is None else "POST",
        )
        for name, value in (writer_header() if path == "operations" else {}).items():
            request.add_header(name, value)
        with ledger_link.urlopen(request, self.timeout) as response:
            return json.loads(response.read())

    def collection(self, slug: str, path: str) -> list:
        """Every row of a collection, read page by page. A collection that changes between two pages is read
        again: a stored one from the export, and a hierarchy or the task list of a focus target, which no export
        holds, from its first page, giving up with the conflict after the retries."""
        rows, query, snapshot, restarts = [], {"limit": 100}, None, itertools.count()
        swarm = path.startswith("swarm/")
        read = resources.swarm_read if swarm else partial(resources.read, cache={})
        while True:
            try:
                reply = (
                    self.request(slug, f"{path}?{urlencode(query)}")
                    if snapshot is None
                    else read(snapshot, path, query)
                )
            except urllib.error.HTTPError as exc:
                replay, error = failure(exc)
                if replay.code != 409 or error.get("code") != "revision_conflict":
                    raise replay from None
                rows, query = [], {"limit": 100}
                if path.split("/")[0] in READ_AGAIN:
                    attempt = next(restarts)
                    if attempt == RETRIES:
                        raise replay from None
                    time.sleep(random.uniform(BACKOFF * 2**attempt / 2, BACKOFF * 2**attempt))
                    continue
                snapshot = self.request(slug, "swarm/export" if swarm else "export", {})["data"]
                continue
            rows.extend(reply["data"])
            if reply["next_cursor"] is None:
                return rows
            query["cursor"] = reply["next_cursor"]

    def snapshot(self, slug: str) -> dict:
        state = self.export(slug) if KEPT is not None else self.stored_export(slug)
        from scripts.swarm_ledger import ledger_gate

        state["_meta"]["crew"] = ledger_gate.crew(state["_meta"])
        return state

    def export(self, slug: str, kept: dict | None = None) -> dict:
        """The full export, read as the changes since the one this process kept for this server and ledger."""
        kept = KEPT if kept is None else kept
        key = (self.base, slug)
        generation, held = kept.get(key, (0, None))
        try:
            reply = self.request(slug, "export", {"since": generation} | held_revision(last_revision(held)))
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
            kept.pop(key, None)
            return self.request(slug, "export", {})["data"]
        try:
            state = patched(held, reply["changes"]) if "changes" in reply else reply["data"]
        except (KeyError, IndexError, TypeError, AttributeError):
            kept.pop(key, None)
            return self.export(slug, kept)
        kept[key] = (reply["generation"], state)
        return thawed(state)

    def changes(
        self,
        slug: str,
        since: int,
        parts: tuple[str, ...],
        scope: live_rows.Scope | None = None,
        events_after: int | None = None,
    ) -> dict[str, Any]:
        """The export of the named parts as the changes since generation since, or in full when the server no
        longer holds every change after it; read again without events_after when a server refuses it."""
        scope = live_rows.Scope() if scope is None else scope
        payload = {"since": since, "parts": list(parts), "closed": scope.closed, "frozen": scope.frozen}
        try:
            return self.request(slug, "export", payload | held_revision(events_after))
        except urllib.error.HTTPError as exc:
            if exc.code != 400 or events_after is None:
                raise
            return self.request(slug, "export", payload)

    def stored_export(self, slug: str) -> dict:
        """The full export, read as the changes since the one the last command on this host stored for it."""
        path, kept = export_file(self.base, slug), {}
        stored = read_export_file(path)
        if stored is not None:
            kept[(self.base, slug)] = stored
        state = self.export(slug, kept)
        fresh = kept.get((self.base, slug))
        if fresh is not None and (stored is None or fresh[0] != stored[0]):
            write_export_file(path, *fresh)
        return state

    def mutate(self, slug: str, operations: list) -> dict:
        unpinned = [
            operation
            for operation in operations
            if not operation.get("expected_revision")
            and operation["op"] != "task_add"
            and not schemas.filed_here(operation)
        ]
        pinned = {schemas.target(operation) for operation in operations if operation.get("expected_revision")}
        fetched = {schemas.target(operation) for operation in unpinned} - pinned
        for attempt in itertools.count():
            try:
                return self.send(slug, operations)
            except urllib.error.HTTPError as exc:
                replay, error = failure(exc)
            if replay.code == 403 and "details" in error:
                return error["details"]
            if not retryable(replay, error, fetched):
                raise replay
            if attempt == RETRIES:
                raise exhausted(replay, error, fetched)
            for operation in unpinned:
                operation.pop("expected_revision", None)
            since = time.perf_counter()
            time.sleep(random.uniform(BACKOFF * 2**attempt / 2, BACKOFF * 2**attempt))
            write_parts.add({"retry": error["code"], "pause_ms": round((time.perf_counter() - since) * 1000)})

    def send(self, slug: str, operations: list) -> dict:
        guards, ops = {}, []
        for operation in operations:
            if revision := operation.get("expected_revision"):
                path = schemas.target(operation)
                if guards.setdefault(path, revision) != revision:
                    raise ValueError(f"one batch pins {path} to two revisions: {guards[path]} and {revision}")
        operation_id = operations[0].setdefault("operation_id", uuid.uuid4().hex)
        for operation in operations:
            if operation["op"] != "task_add" and not schemas.filed_here(operation):
                path = schemas.target(operation)
                if path not in guards:
                    guards[path] = self.request(slug, path)["revision"]
                operation.setdefault("expected_revision", guards[path])
            ops.append(
                {key: value for key, value in operation.items() if key not in ("expected_revision", "operation_id")}
            )
        return self.request(slug, "operations", {"operation_id": operation_id, "ops": ops, "guards": guards})


def failure(exc: urllib.error.HTTPError) -> tuple[urllib.error.HTTPError, dict]:
    body = exc.read()
    replay = urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.hdrs, io.BytesIO(body))
    try:
        error = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        return replay, {}
    return replay, error if isinstance(error, dict) else {}


def writer_header() -> dict:
    try:
        return {schemas.WORKTREE_HEADER: quote(os.getcwd())}
    except FileNotFoundError:
        return {}


def retryable(replay: urllib.error.HTTPError, error: dict, fetched: set) -> bool:
    if replay.code != 409 or error.get("code") != "revision_conflict":
        return False
    path = (error.get("details") or {}).get("path")
    return path in fetched if path else bool(fetched)


def exhausted(replay: urllib.error.HTTPError, error: dict, fetched: set) -> urllib.error.HTTPError:
    where = (error.get("details") or {}).get("path") or ", ".join(sorted(fetched))
    message = f"revision conflict on {where} persisted after {RETRIES} retries"
    detail = ": ".join(part for part in (error.get("message"), message) if part)
    body = json.dumps({"error": {**error, "message": detail}}).encode()
    return urllib.error.HTTPError(replay.url, replay.code, message, replay.hdrs, io.BytesIO(body))
