import json
import os
import re
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.context import context_usage, doctrine_triggers, injection_trace, instructions_loaded, profile_chain
from hooks.targets import current_target
from hooks.targets.capabilities import steers_compaction_summary
from scripts.platform_compat import file_lock
from scripts.swarm import naming

JSON_NAME = "compaction-handoff.json"
MARKDOWN_NAME = "compaction-handoff.md"
ORDERS_NAME = "compaction-handoff.orders.jsonl"
SESSION = re.compile(r"[A-Za-z0-9_-]+")
VERSION = 1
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
| `numbers` | The context size before the compaction, the limit and the count of compactions | Know how often this session compacted |
| `compactions` | Each compaction with its time, its trigger, the size before and after it, the calls refused after it and when the brief opened the gate | See when the context was last cut |
| `files` | Where this pair lies | Update the Markdown there |
"""


def scratch_root() -> Path:
    return Path.home() / "scratchpad"


def pair(session_id: str, cwd: str, environ: Mapping[str, str]) -> tuple[Path, Path] | None:
    try:
        name = naming.own_scratch(environ, cwd or str(Path.cwd()), session_id)
    except naming.NamingError:
        return None
    folder = scratch_root() / name
    return folder / JSON_NAME, folder / MARKDOWN_NAME


def own_pair(session_id: str, cwd: str, environ: Mapping[str, str]) -> tuple[Path, Path] | None:
    if not SESSION.fullmatch(session_id):
        return None
    pin = Path(config.AGENTIHOOKS_HOME) / "compaction-handoff" / session_id
    try:
        pinned = pin.read_text().strip()
    except OSError:
        pinned = ""
    if pinned:
        return Path(pinned) / JSON_NAME, Path(pinned) / MARKDOWN_NAME
    found = pair(session_id, cwd, environ)
    if found:
        pin.parent.mkdir(parents=True, exist_ok=True)
        pin.write_text(str(found[0].parent))
    return found


def _own(payload: Mapping[str, Any]) -> tuple[str, Path, Path] | None:
    session = str(payload.get("session_id") or "")
    if not config.COMPACTION_HANDOFF or not session or payload.get("agent_id"):
        return None
    found = own_pair(session, str(payload.get("cwd") or ""), os.environ)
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


def lifted(data: Path, session: str, refused: int) -> None:
    with file_lock(_lock(data)):
        doc = _read(data)
        rows: list[dict[str, Any]] = doc.setdefault("compactions", [])
        if not rows or rows[-1].get("gate_lifted_at"):
            rows.append({"at": _now(), "trigger": None, "context_tokens": None})
        rows[-1].update(refused=refused, gate_lifted_at=_now(), context_tokens_after=context_usage.used_tokens(session))
        _write(data, doc)


def start(payload: Mapping[str, Any]) -> str:
    own = _own(payload)
    if own and not own[2].exists():
        own[2].parent.mkdir(parents=True, exist_ok=True)
        own[2].write_text(TEMPLATE)
    if own and payload.get("source") == "compact":
        from hooks.context import compaction_gate

        compaction_gate.arm(own[0])
    return ""


def order(payload: Mapping[str, Any]) -> str:
    own, text = _own(payload), str(payload.get("prompt") or "")
    if own and text:
        own[1].parent.mkdir(parents=True, exist_ok=True)
        with file_lock(_lock(own[1])), own[1].with_name(ORDERS_NAME).open("a") as kept:
            kept.write(json.dumps({"at": _now(), "text": text}, ensure_ascii=False) + "\n")
    return ""


def snapshot(payload: Mapping[str, Any]) -> str:
    own = _own(payload)
    if not own:
        return ""
    session, data, markdown = own
    home, tokens = doctrine_triggers.session_home(), context_usage.used_tokens(session)
    written = datetime.fromtimestamp(markdown.stat().st_mtime, UTC) if markdown.exists() else None
    with file_lock(_lock(data)):
        doc = _read(data)
        compactions = [
            *doc.get("compactions", []),
            {"at": _now(), "trigger": payload.get("trigger"), "context_tokens": tokens},
        ]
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
                "compact_at": config.AUTO_COMPACT_AT * 1000,
                "compactions": len(compactions),
                "markdown_written_at": written.isoformat(timespec="seconds") if written else None,
            },
            compactions=compactions,
            files={"json": str(data), "markdown": str(markdown)},
        )
        _write(data, doc)
    return SUMMARY.format(json=data, markdown=markdown) if steers_compaction_summary() else ""
