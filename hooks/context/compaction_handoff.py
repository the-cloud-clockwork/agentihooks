import json
import os
import re
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from itertools import dropwhile
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.context import (
    context_usage,
    doctrine_triggers,
    injection_trace,
    instructions_loaded,
    profile_chain,
    session_primitives,
)
from hooks.lifecycle.lease import SCRATCH_LEASE
from hooks.targets import current_target
from hooks.targets.capabilities import steers_compaction_summary
from scripts.platform_compat import file_lock
from scripts.swarm import naming

JSON_NAME = "compaction-handoff.json"
MARKDOWN_NAME = "compaction-handoff.md"
ORDERS_NAME = "compaction-handoff.orders.jsonl"
STATE = ("compaction-handoff", "compaction-gate", "compaction-prepare")
SESSION = re.compile(r"[A-Za-z0-9_-]+")
VERSION = 1
KEY_MAP = "## Key map"
BOUNDARY = "compact_boundary"
CODEX_CUT, CODEX_REPORTED = 90, 95
Rows = list[dict[str, Any]]
Mark = Callable[[Rows, Mapping[str, Any], int | None], Rows]
SUMMARY = (
    "The state of this session is kept in two files, {json} and {markdown}, which the agent reads right after this "
    "compaction. Summarise only what they do not hold: the last exchange, the work in flight and what was decided "
    "since the Markdown file was last written. Do not restate rules or instructions."
)
TEMPLATE = """# Compaction handoff

Kept by the agent of this session. Update it after every order of the operator and before a compaction. After a
compaction read it together with compaction-handoff.json, which only the hooks write.

## Intent

What this session is for, in two or three sentences.

## Orders in force

Each order of the operator that still holds, with its time. His words stand in `orders` of the JSON.

## Pending work and next step

What is open, what you were doing, and the next step.

## Automations and what to do when each fires

Each cron, timer, monitor or background command: why it exists and what to do when it fires.

## Decisions and things not to do

Decisions taken, each with its reason, and what the operator forbade.

## Files that matter

Paths you will need again, one line each on why.

## Key map

| JSON key | Holds | After a compaction |
|---|---|---|
| `session` | The id, harness, folder, agent name and swarm of this session, and its transcript | Know who you are and where you work |
| `profile` | The profile home, its chain and its overlays | Know which profile and rules you run under |
| `instructions` | Every instruction file the harness loaded, with the reason of its last load | A file whose reason is not `compact` was not loaded again: read it when you need it |
| `orders` | Every prompt the operator typed, word for word, with its time | His words outrank the summary |
| `numbers` | The context size when the JSON was written, the limit the install wrote, the window the harness of this session really runs with, the count of compactions that happened and the counts of schedules, live sub agents and open inbox items | Know how often this session compacted and how much it holds |
| `compactions` | Each compaction the harness prepared, with the time, the trigger and the size at its event before a compaction; `confirmed_at` and `context_tokens_at_cut` once the session start after it showed that it happened, then the calls refused after it, the size after it, when the brief opened the gate and, from the session record of Claude Code, `pre_tokens`, `post_tokens` and `prepared_ahead` | A row without `confirmed_at` did not happen in this session: the harness prepares a compaction ahead of the cut and a session can end before it, and `not_in_record` marks one the session record does not hold, such as a sub agent's |
| `files` | Where this pair lies | Update the Markdown there |
| `schedules` | The session crons of the harness and the crons, timers, stopwatches and workflow schedules this session owns in the agentihooks scheduler | A session cron ends with its process: set it again when it is gone. What to do when each fires stands in your Markdown |
| `subagents` | The sub agents that ran when the JSON was written, with their start | Their answers still arrive: wait for them, do not start them again |
| `inbox` | The open inbox items of this session, with sender, state, time and text | Answer or close each one |
| `tasks` | The task list as the last task tool call left it, without what is done | Go on with them |
| `background` | Each background command and monitor this session started and neither stopped nor saw end, with its id, command and output file | One may have ended since: check before you count on it |
| `gaps` | Each key whose source did not answer when the JSON was written, with the error | A key named here is unknown, not empty: look yourself |
"""
MAP = TEMPLATE[TEMPLATE.index(KEY_MAP) :].rstrip()


def scratch_root() -> Path:
    return Path.home() / "scratchpad"


def pair(session_id: str, cwd: str, environ: Mapping[str, str]) -> tuple[Path, Path] | None:
    try:
        name = naming.own_scratch(environ, cwd or str(Path.cwd()), session_id)
    except naming.NamingError:
        return None
    folder = scratch_root() / name
    return folder / JSON_NAME, folder / MARKDOWN_NAME


def pinned(pin: Path) -> list[str]:
    try:
        return pin.read_text().splitlines()
    except OSError:
        return []


def own_pair(session_id: str, cwd: str, environ: Mapping[str, str]) -> tuple[Path, Path] | None:
    if not SESSION.fullmatch(session_id):
        return None
    pin = Path(config.AGENTIHOOKS_HOME) / STATE[0] / session_id
    held = pinned(pin)
    if held and held[0].strip():
        return Path(held[0].strip()) / JSON_NAME, Path(held[0].strip()) / MARKDOWN_NAME
    found = pair(session_id, cwd, environ)
    if found:
        pin.parent.mkdir(parents=True, exist_ok=True)
        pin.write_text(str(found[0].parent))
    return found


def _own(payload: Mapping[str, Any]) -> tuple[str, Path, Path] | None:
    session, transcript = str(payload.get("session_id") or ""), str(payload.get("transcript_path") or "")
    if not config.COMPACTION_HANDOFF or not session or payload.get("agent_id"):
        return None
    found = own_pair(session, str(payload.get("cwd") or ""), os.environ)
    pin = Path(config.AGENTIHOOKS_HOME) / STATE[0] / session
    held = pinned(pin) if found and transcript else []
    if len(held) == 1:
        pin.write_text(f"{held[0]}\n{transcript}")
    return (session, *found) if found else None


def _read(path: Path) -> dict[str, Any]:
    try:
        held: Any = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", held) if isinstance(held, dict) else {}


def _lock(data: Path) -> Path:
    return data.with_name(f"{data.name}.lock")


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    draft.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    draft.replace(path)


def _row(line: str) -> dict[str, Any] | None:
    try:
        row: Any = json.loads(line)
    except ValueError:
        return None
    return cast("dict[str, Any]", row) if isinstance(row, dict) else None


def _orders(data: Path, held: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        lines = data.with_name(ORDERS_NAME).read_text().splitlines()
    except OSError:
        lines = []
    kept = [row for line in lines if (row := _row(line))]
    return [*(row for row in held if row not in kept), *kept]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def size(session: str) -> tuple[int | None, int]:
    limit = config.AUTO_COMPACT_AT * 1000
    used = context_usage.used_tokens(session)
    if used is None and current_target() == "codex":
        from scripts.codex_context import codex_context

        found = codex_context(session)
        if found:
            return found.used, min(limit, found.window * CODEX_CUT // CODEX_REPORTED)
    return used, limit


def instructions(session: str) -> list[dict[str, Any]]:
    last: dict[str, dict[str, Any]] = {}
    for row in injection_trace.trace(session):
        if row.get("layer") == instructions_loaded.LAYER:
            locator: dict[str, Any] = row.get("locator") or {}
            held = {name: locator.get(name) for name in ("path", "reason", "characters")}
            last[str(locator.get("path"))] = {**held, "at": row.get("at")}
    return list(last.values())


def refresh(data: Path) -> dict[str, Any]:
    with file_lock(_lock(data)):
        doc = _read(data)
        orders = _orders(data, doc.get("orders", []))
        if orders != doc.get("orders", []):
            doc["orders"] = orders
            _write(data, doc)
    return doc


def own_words(text: str) -> str:
    head, _, tail = text.partition(KEY_MAP)
    below = dropwhile(lambda line: not line.strip() or line.startswith("|"), tail.splitlines(keepends=True))
    return head + "".join(below)


def blank(text: str) -> bool:
    return own_words(text) == own_words(TEMPLATE)


def happened(row: Mapping[str, Any]) -> bool:
    return bool(row.get("confirmed_at"))


def _prepared(rows: Rows, payload: Mapping[str, Any], tokens: int | None) -> Rows:
    return [*rows, {"at": _now(), "trigger": payload.get("trigger"), "context_tokens": tokens}]


def _size(record: object) -> int | None:
    try:
        return Path(str(record)).stat().st_size if record else None
    except OSError:
        return None


def _confirmed(rows: Rows, payload: Mapping[str, Any], tokens: int | None) -> Rows:
    now, waits = _now(), bool(rows) and not happened(rows[-1])
    held: dict[str, Any] = rows[-1] if waits else {"at": now, "trigger": None, "context_tokens": None}
    cut = max((count for count in (held.get("context_tokens"), tokens) if count), default=None)
    seen = {"confirmed_at": now, "context_tokens_at_cut": cut, "record_bytes": _size(payload.get("transcript_path"))}
    return [*(rows[:-1] if waits else rows), {**held, **seen}]


def _cut(record: Path, offset: int) -> dict[str, Any] | None:
    found: dict[str, Any] | None = None
    with record.open("rb") as lines:
        lines.seek(offset)
        for line in lines:
            entry = (_row(line.decode(errors="replace")) if BOUNDARY.encode() in line else None) or {}
            if entry.get("subtype") == BOUNDARY and not entry.get("isSidechain") and not entry.get("agentId"):
                found = entry.get("compactMetadata") or {}
    return found


def _recorded(doc: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    session: Mapping[str, Any] = doc.get("session") or {}
    record, offset = Path(str(session.get("transcript") or "")), row.get("record_bytes")
    if session.get("harness") != "claude" or not isinstance(offset, int) or not record.is_file():
        return {}
    cut = _cut(record, offset)
    if cut is None:
        return {"confirmed_at": None, "not_in_record": True}
    return {
        "pre_tokens": cut.get("preTokens"),
        "post_tokens": cut.get("postTokens"),
        "prepared_ahead": bool(cut.get("precomputed")),
    }


def lifted(data: Path, session: str, refused: int) -> None:
    with file_lock(_lock(data)):
        doc = _read(data)
        rows: Rows = doc.get("compactions", [])
        closed = [row for row in rows if happened(row) and not row.get("gate_lifted_at")]
        if not closed:
            closed = _confirmed([], {}, None)
            rows = [*rows, *closed]
        after = size(session)[0]
        closed[-1].update(refused=refused, gate_lifted_at=_now(), context_tokens_after=after)
        closed[-1].update(_recorded(doc, closed[-1]))
        doc["compactions"] = rows
        doc.setdefault("numbers", {})["compactions"] = sum(map(happened, rows))
        _write(data, doc)


def forget(session: str, home: Path | None = None) -> None:
    for name in STATE:
        (Path(home or config.AGENTIHOOKS_HOME) / name / session).unlink(missing_ok=True)


def _lease(session: str, folder: Path) -> None:
    from hooks.lifecycle.guard import caller_holder
    from hooks.lifecycle.lease import add_holder, read_lease
    from hooks.lifecycle.model import Holder

    root = scratch_root()
    if not folder.is_relative_to(root):
        return
    unit = root.joinpath(*folder.relative_to(root).parts[:2])
    lease = read_lease(unit, "scratch")
    if not (lease and any(holder.session_id == session for holder in lease.holders)):
        add_holder(unit, "scratch", caller_holder(session) or Holder(session, 0, 0, ""), time.time())


def start(payload: Mapping[str, Any]) -> str:
    own = _own(payload)
    if not own:
        return ""
    compacted = payload.get("source") == "compact"
    if not own[2].exists():
        own[2].parent.mkdir(parents=True, exist_ok=True)
        own[2].write_text(TEMPLATE)
    if compacted:
        from hooks.context import compaction_gate

        compaction_gate.arm(own[0])
    _lease(own[0], own[2].parent)
    if compacted:
        _write_state(own, payload, _confirmed)
    return ""


def tool(payload: Mapping[str, Any]) -> str:
    own = _own(payload) if session_primitives.concerns(payload) else None
    if own:
        with file_lock(_lock(own[1])):
            doc = _read(own[1])
            if session_primitives.record(doc, payload, _now()):
                _write(own[1], doc)
    return ""


def notice(payload: Mapping[str, Any]) -> str:
    ended = session_primitives.ended(str(payload.get("prompt") or ""))
    own = _own(payload) if ended else None
    if own and own[1].exists():
        with file_lock(_lock(own[1])):
            doc = _read(own[1])
            if session_primitives.drop(doc, ended):
                _write(own[1], doc)
    return ""


def end(payload: Mapping[str, Any]) -> str:
    own = _own(payload)
    if not own:
        return ""
    session, data, markdown = own
    folder = data.parent
    with file_lock(_lock(data)):
        try:
            laid = markdown.read_text()
        except FileNotFoundError:
            laid = TEMPLATE
        except OSError:
            return ""
        if not blank(laid) or data.exists() or data.with_name(ORDERS_NAME).exists():
            return ""
        markdown.unlink(missing_ok=True)
        left = {entry.name for entry in folder.iterdir()} - {_lock(data).name}
        if folder.name == naming.session_folder(session) and left <= {SCRATCH_LEASE}:
            for name in (*left, _lock(data).name):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()
        forget(session)
    return ""


def order(payload: Mapping[str, Any]) -> str:
    own, text = _own(payload), str(payload.get("prompt") or "")
    if own and text:
        own[1].parent.mkdir(parents=True, exist_ok=True)
        with file_lock(_lock(own[1])), own[1].with_name(ORDERS_NAME).open("a") as kept:
            kept.write(json.dumps({"at": _now(), "text": text}, ensure_ascii=False) + "\n")
    return ""


def _write_state(own: tuple[str, Path, Path], payload: Mapping[str, Any], mark: Mark) -> None:
    session, data, markdown = own
    home, (tokens, limit) = doctrine_triggers.session_home(), size(session)
    written = datetime.fromtimestamp(markdown.stat().st_mtime, UTC) if markdown.exists() else None
    held = session_primitives.gathered(session, os.environ.get("AGENTIHOOKS_AGENT_NAME") or "")
    counts = held.pop("counts")
    with file_lock(_lock(data)):
        doc = _read(data)
        compactions = mark(doc.get("compactions", []), payload, tokens)
        doc.update(
            version=VERSION,
            written_at=_now(),
            session={
                "id": session,
                "harness": current_target(),
                "cwd": payload.get("cwd"),
                "agent": os.environ.get("AGENTIHOOKS_AGENT_NAME"),
                "swarm": os.environ.get("AGENTIHOOKS_SWARM"),
                "transcript": payload.get("transcript_path"),
            },
            profile={
                "home": str(home),
                "chain": profile_chain.rendered_chain(home),
                "overlays": profile_chain.rendered_overlays(home),
            },
            instructions=instructions(session),
            orders=_orders(data, doc.get("orders", [])),
            numbers={
                "context_tokens": tokens,
                "compact_at": limit,
                "harness_window": context_usage.window_in(os.environ),
                "compactions": sum(map(happened, compactions)),
                "markdown_written_at": written.isoformat(timespec="seconds") if written else None,
                **counts,
            },
            compactions=compactions,
            files={"json": str(data), "markdown": str(markdown)},
            tasks=doc.get("tasks", []),
            background=session_primitives.running(doc.get("background"), _now()),
            **held,
        )
        _write(data, doc)


def snapshot(payload: Mapping[str, Any]) -> str:
    own = _own(payload)
    if not own:
        return ""
    _write_state(own, payload, _prepared)
    return SUMMARY.format(json=own[1], markdown=own[2]) if steers_compaction_summary() else ""
