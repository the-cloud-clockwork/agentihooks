import os
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from hooks.context import session_crons
from hooks.lifecycle import helpers

ROWS = 20
TEXT = 300
KINDS = ("cron", "timer", "stopwatch")
KEPT = ("tasks", "background")
LISTS = ("schedules", "subagents", "inbox", *KEPT)
TASK_TOOLS = frozenset({"TodoWrite", "update_plan", "TaskCreate", "TaskUpdate"})
STARTERS = frozenset({"Bash", "Monitor"})
STOP = "TaskStop"
DONE = frozenset({"completed", "deleted"})
ENDED = frozenset({"completed", "failed", "killed"})
NOTICE = "<task-notification>"
TASK = re.compile(r"<task-id>([^<\s]+)</task-id>")
STATUS = re.compile(r"<status>([a-z_]+)</status>")
PROCESS = re.compile(r"Process running with session ID (\d+)")
CREATED = re.compile(r"Task #(\S+) created")
Row = dict[str, Any]


def _cut(text: object) -> str:
    words = " ".join(str(text or "").split())
    return words if len(words) <= TEXT else f"{words[:TEXT]} [cut]"


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


def _named(given: object) -> Row:
    return cast("Row", given) if isinstance(given, dict) else {}


def _rows(given: object) -> list[Row]:
    return (
        [cast("Row", row) for row in cast("list[object]", given) if isinstance(row, dict)]
        if isinstance(given, list)
        else []
    )


def _session_crons() -> list[Row]:
    return [
        {
            "kind": "session cron",
            "id": job_id,
            "cron": job.get("cron"),
            "recurring": job.get("recurring"),
            "prompt": _cut(job.get("prompt")),
        }
        for job_id, job in session_crons.jobs().items()
    ]


def _entry(view: Mapping[str, Any]) -> Row:
    workflow = next((slot for slot in _rows(view.get("targets")) if slot.get("kind") == "workflow"), None)
    row: Row = {
        "kind": "workflow schedule" if workflow else view.get("kind"),
        "id": view.get("id"),
        "state": view.get("state"),
        "due": _time(float(view.get("due") or 0)),
        "payload": _cut(view.get("payload")),
    }
    if workflow:
        row["workflow"] = workflow.get("name")
    return {**row, **{name: view[name] for name in ("expression", "timezone", "limit") if name in view}}


def _scheduled(session: str, agent: str) -> list[Row]:
    import scripts.scheduler as scheduling
    from scripts.scheduler import commands, core

    owners = {session, agent} - {""}
    scheduler: Any = scheduling.Scheduler()
    records = cast("list[Row]", scheduler.records())
    views = [
        commands.describe(record)
        for record in records
        if record.get("kind") in KINDS and record.get("state") in core.OPEN and record.get("owner") in owners
    ]
    return [_entry(view) for view in sorted(views, key=lambda view: float(view.get("due") or 0))]


def _subagents(session: str) -> list[Row]:
    folder, moment = helpers.folder(session), time.time()
    records = sorted(folder.iterdir(), key=lambda record: record.name) if folder.is_dir() else []
    return [
        {"id": record.name, "started_at": _time(record.stat().st_mtime)}
        for record in records
        if helpers.fresh(record, moment)
    ]


def _inbox(session: str) -> list[Row]:
    from hooks.context import inbox_delivery
    from scripts.inbox import cli

    environ = dict(os.environ)
    environ["CLAUDE_CODE_SESSION_ID"] = environ.get("CLAUDE_CODE_SESSION_ID") or session
    store = inbox_delivery.connect(environ)
    return [
        {
            "id": item.id,
            "sender": item.sender,
            "state": item.state,
            "at": _time(item.created_at / 1000),
            "text": _cut(item.text),
        }
        for item in store.open_mail(cli.identity(environ))
    ]


def _faults() -> tuple[type[BaseException], ...]:
    from scripts.events import state
    from scripts.storage.errors import StoreError

    plain = (OSError, RuntimeError, LookupError, ValueError, TypeError, AttributeError, ImportError, StoreError)
    plain = (*plain, ArithmeticError)
    return (*plain, *state.unavailable(), *state.refused())


def gathered(session: str, agent: str) -> Row:
    faults = _faults()
    found: dict[str, list[Row]] = {"schedules": [], "subagents": [], "inbox": []}
    gaps: dict[str, str] = {}
    readers: tuple[tuple[str, Callable[[], list[Row]]], ...] = (
        ("schedules", _session_crons),
        ("schedules", lambda: _scheduled(session, agent)),
        ("subagents", lambda: _subagents(session)),
        ("inbox", lambda: _inbox(session)),
    )
    for key, read in readers:
        try:
            found[key] += read()
        except faults as error:
            gaps[key] = _cut("; ".join(filter(None, [gaps.get(key), f"{type(error).__name__}: {error}"])))
    counts = {
        "schedules": len(found["schedules"]),
        "live_subagents": len(found["subagents"]),
        "open_inbox_items": len(found["inbox"]),
    }
    return {**{key: rows[:ROWS] for key, rows in found.items()}, "gaps": gaps, "counts": counts}


def _task(name: str, answer: object) -> str:
    reply = _named(answer)
    if name == "Monitor":
        return str(reply.get("taskId") or "")
    found = PROCESS.match(answer) if isinstance(answer, str) else None
    return str(reply.get("backgroundTaskId") or (found.group(1) if found else ""))


def concerns(payload: Mapping[str, Any]) -> bool:
    name = payload.get("tool_name")
    if name in TASK_TOOLS or name == STOP:
        return True
    return name in STARTERS and bool(_task(str(name), payload.get("tool_response")))


def _listed(entries: object, text: str) -> list[Row]:
    return [
        {"text": _cut(row.get(text)), "state": str(row.get("status") or "pending")}
        for row in _rows(entries)
        if row.get("status") not in DONE
    ]


def _task_id(answer: object) -> str:
    reply = _named(answer)
    named = CREATED.search(answer) if isinstance(answer, str) else None
    return str(_named(reply.get("task")).get("id") or reply.get("id") or (named.group(1) if named else ""))


def _tasks(kept: list[Row], name: str, fields: Row, answer: object) -> list[Row]:
    if name == "TodoWrite":
        return _listed(fields.get("todos"), "content")
    if name == "update_plan":
        return _listed(fields.get("plan"), "step")
    if name == "TaskCreate":
        return [*kept, {"id": _task_id(answer), "text": _cut(fields.get("subject")), "state": "pending"}]
    task = str(fields.get("taskId") or "")
    change: Row = {}
    if fields.get("status"):
        change["state"] = str(fields["status"])
    if fields.get("subject"):
        change["text"] = _cut(fields["subject"])
    changed = [{**row, **change} if str(row.get("id")) == task else row for row in kept]
    return [row for row in changed if row.get("state") not in DONE]


def _started(name: str, fields: Row, answer: object, at: str) -> Row:
    reply = _named(answer)
    row: Row = {
        "id": _task(name, answer),
        "kind": "monitor" if name == "Monitor" else "command",
        "command": _cut(fields.get("command")),
        "description": _cut(fields.get("description")),
        "started_at": at,
    }
    if name != "Monitor":
        return {**row, "output": reply.get("backgroundOutputPath")}
    lasts = reply.get("timeoutMs") or fields.get("timeout_ms")
    if reply.get("persistent") or not lasts:
        return {**row, "expires_at": None}
    expires = datetime.fromisoformat(at) + timedelta(milliseconds=float(lasts))
    return {**row, "expires_at": expires.isoformat(timespec="seconds")}


def record(doc: Row, payload: Mapping[str, Any], at: str) -> bool:
    name, fields, answer = (
        str(payload.get("tool_name") or ""),
        _named(payload.get("tool_input")),
        payload.get("tool_response"),
    )
    if name in TASK_TOOLS:
        doc["tasks"] = _tasks(_rows(doc.get("tasks")), name, fields, answer)
        return True
    kept = _rows(doc.get("background"))
    if name == STOP:
        return drop(doc, {str(fields.get("task_id") or fields.get("shell_id") or "")})
    if name not in STARTERS or not _task(name, answer):
        return False
    row = _started(name, fields, answer, at)
    doc["background"] = [*(held for held in kept if held.get("id") != row["id"]), row]
    return True


def ended(prompt: str) -> set[str]:
    found: set[str] = set()
    for block in prompt.split(NOTICE)[1:]:
        own = block.split("</task-notification>")[0]
        task, status = TASK.search(own), STATUS.search(own)
        if task and status and status.group(1) in ENDED:
            found.add(task.group(1))
    return found


def drop(doc: Row, tasks: set[str]) -> bool:
    kept = _rows(doc.get("background"))
    left = [row for row in kept if str(row.get("id")) not in tasks]
    if len(left) == len(kept):
        return False
    doc["background"] = left
    return True


def running(rows: object, at: str) -> list[Row]:
    return [row for row in _rows(rows) if not row.get("expires_at") or str(row["expires_at"]) >= at]
