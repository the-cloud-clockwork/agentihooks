import json
import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.context import compaction_handoff as handoff
from hooks.context import session_primitives, shell_commands
from hooks.targets import current_target
from hooks.targets.capabilities import tells_instruction_loads
from hooks.targets.normalizer import exec_calls

BUDGET = 24_000
MARKDOWN_BUDGET = 9_000
ORDERS_BUDGET = 8_000
INSTRUCTIONS_ROOM = 1_500
SHOWN_COMPACTIONS = 5
PASSING_TOOLS = frozenset(
    {"Read", "Glob", "Grep", "LS", "NotebookRead", "ToolSearch", "FetchInboxMessage", "mcp__inbox__reply"}
)
READ_COMMANDS = frozenset({"cat", "head", "tail", "ls", "grep", "wc", "nl"})
OWN_FILES = frozenset({"CLAUDE.md", "AGENTS.md"})
REFUSAL = (
    "BLOCKED: this session was compacted, so what it knew at its start may be gone. Run agentihooks compaction brief "
    "before any other tool, alone, with no pipe, redirect, chained command or output cap, and read its whole output: "
    "it prints the compaction handoff of this session, the orders the operator typed and the instruction files the "
    "harness did not load again. A seat runs agentihooks seat brief first. Reading, the inbox and a handoff pass."
)
CAPPED = (
    "BLOCKED: this call cuts the brief to {cap} tokens and it holds about {needed}. Run agentihooks compaction brief "
    "again with no output cap, or one of at least {needed} tokens, and read its whole output: it holds the orders "
    "the operator typed."
)
CAP = re.compile(r'max_output_tokens"?\s*:\s*(\d+)')
CHARACTERS_A_TOKEN = 3
PREPARE = (
    "BLOCKED: this session holds {used} thousand tokens, past {edge} thousand, and compacts at {limit} thousand. "
    "Before it does, write your compaction handoff {markdown}: the intent, the orders in force, pending work and the "
    "next step, automations, decisions and the files that matter. Writing that file opens this gate. Reading, the "
    "inbox and a handoff pass."
)
WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})
HANDS_OVER = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_QUICK_SEAT")
UNTOLD = "This harness does not tell which instruction files it loaded again: read yours again when you need them."
LAST = "Last compaction: {confirmed_at}, {trigger}, {context_tokens_at_cut} tokens at the cut, prepared at {at}."
PREPARED = " Prepared by the harness with no compaction after it: {count}, the last at {at}."
PUT_BACK = "Codex puts its start context back after a compaction, the AGENTS.md chain included: nothing to read again."


def _marker(session: str) -> Path | None:
    if not handoff.SESSION.fullmatch(session):
        return None
    return Path(config.AGENTIHOOKS_HOME) / "compaction-gate" / session


def arm(session: str) -> None:
    marker = _marker(session)
    if marker and config.COMPACTION_GATE:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("0")


def _program(command: str) -> str:
    if "exec_command" not in command:
        return command
    from scripts.gates.first_read import EXEC_PROGRAM

    calls = exec_calls(command) if EXEC_PROGRAM.fullmatch(command) else []
    return str(calls[0].get("cmd") or "") if len(calls) == 1 else command


def _words(command: str) -> list[str]:
    text = _program(command)
    if not text or any(mark in text for mark in ("$(", "${", "`", "\n")):
        return []
    try:
        found = shell_commands.commands(text)
    except ValueError:
        return []
    return found[0] if len(found) == 1 else []


def _ours(words: list[str]) -> bool:
    return bool(words) and (
        words[0] == "agentihooks" or (words[0].startswith("/") and Path(words[0]).name == "agentihooks")
    )


def _is_brief(words: list[str], session: str) -> bool:
    return _ours(words) and words[1:3] == ["compaction", "brief"] and words[3:] in ([], ["--session", session])


def _passes(words: list[str]) -> bool:
    if not words:
        return False
    if words[0] in READ_COMMANDS:
        return not any(set(word) & {"<", ">"} for word in words)
    if not _ours(words) or len(words) < 3:
        return False
    return words[1:] == ["seat", "brief"] or words[1] == "msg" or (words[1] == "swarm" and words[3:4] == ["handoff"])


def _refused(marker: Path) -> int:
    try:
        return int(marker.read_text() or 0)
    except (OSError, ValueError):
        return 0


def _open(marker: Path, session: str) -> None:
    refused = _refused(marker)
    marker.unlink(missing_ok=True)
    found = handoff.own_pair(session, "", os.environ)
    if found:
        handoff.lifted(found[0], session, refused)


def _writes(tool_name: str, tool_input: Mapping[str, Any], markdown: Path) -> bool:
    if tool_name not in WRITE_TOOLS:
        return False
    listed = tool_input.get("file_paths")
    more = cast("list[Any]", listed) if isinstance(listed, list) else []
    named = [str(name) for name in (tool_input.get("file_path"), *more) if name]
    if named:
        return any(Path(name) == markdown for name in named)
    return str(markdown) in str(tool_input.get("content") or "")


def _prepare(tool_name: str, tool_input: Mapping[str, Any], words: list[str], session: str) -> str | None:
    if not config.COMPACTION_HANDOFF or any(os.environ.get(name) for name in HANDS_OVER):
        return None
    asked = Path(config.AGENTIHOOKS_HOME) / "compaction-prepare" / session
    used, limit = handoff.size(session)
    edge, tokens = limit - config.COMPACTION_MARGIN * 1000, used or 0
    if tokens < edge:
        asked.unlink(missing_ok=True)
        return None
    found = handoff.own_pair(session, "", os.environ)
    if not found:
        return None
    if not asked.exists():
        asked.parent.mkdir(parents=True, exist_ok=True)
        asked.write_text("")
    markdown = found[1]
    if markdown.exists() and markdown.stat().st_mtime_ns >= asked.stat().st_mtime_ns:
        return None
    if tool_name in PASSING_TOOLS or _passes(words) or _is_brief(words, session):
        return None
    if _writes(tool_name, tool_input, markdown):
        return None
    return PREPARE.format(used=tokens // 1000, edge=edge // 1000, limit=limit // 1000, markdown=markdown)


def _cut(command: str, session: str) -> str | None:
    cap = CAP.search(command) if "exec_command" in command else None
    text = brief(session, "", os.environ) if cap else None
    if not cap or text is None or int(cap.group(1)) * CHARACTERS_A_TOKEN >= len(text):
        return None
    return CAPPED.format(cap=cap.group(1), needed=len(text) // CHARACTERS_A_TOKEN + 1)


def check(tool_name: str, tool_input: Mapping[str, Any], session_id: str) -> str | None:
    marker = _marker(session_id)
    if not marker or not config.COMPACTION_GATE:
        return None
    command = str(tool_input.get("command") or "") if tool_name == "Bash" else ""
    words = _words(command)
    if not marker.exists():
        return _prepare(tool_name, tool_input, words, session_id)
    cut = _cut(command, session_id) if _is_brief(words, session_id) else None
    if _is_brief(words, session_id) and cut is None:
        _open(marker, session_id)
        return None
    if cut is None and (tool_name in PASSING_TOOLS or _passes(words)):
        return None
    marker.write_text(str(_refused(marker) + 1))
    return cut or REFUSAL


def _time(text: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _orders(doc: Mapping[str, Any], data: Path) -> list[str]:
    rows: list[dict[str, Any]] = doc.get("orders") or []
    kept: list[dict[str, Any]] = []
    used = 0
    for row in reversed(rows):
        used += len(str(row.get("text")))
        if kept and used > ORDERS_BUDGET:
            break
        kept.append(row)
    left = len(rows) - len(kept)
    head = f"## Orders the operator typed, word for word, {len(kept)} of {len(rows)}"
    file = data.with_name(handoff.ORDERS_NAME)
    older = [f"The {left} older ones stand in {file}."] if left else []
    cut = f" [cut here, the whole text stands in {file}]"
    texts = ((row.get("at"), str(row.get("text"))) for row in reversed(kept))
    shown = (f"- {at}: {text if len(text) <= ORDERS_BUDGET else text[:ORDERS_BUDGET] + cut}" for at, text in texts)
    return [head, *older, *shown]


def _markdown(markdown: Path) -> list[str]:
    try:
        laid = markdown.read_text()
    except OSError:
        return [f"## Your Markdown, {markdown}", "It is missing: write it now from the summary."]
    text = handoff.own_words(laid).rstrip()
    lines = [f"## Your Markdown, {markdown}", text[:MARKDOWN_BUDGET].rstrip()]
    if len(text) > MARKDOWN_BUDGET:
        lines.append(f"Cut here after {MARKDOWN_BUDGET} characters: read the rest in the file.")
    if handoff.blank(laid):
        lines.append("It still is the empty template: fill it now from the summary and the orders below.")
    return lines


def _instruction_files(session: str, compacted_at: datetime | None, room: int) -> list[str]:
    lines = ["## Instruction files"]
    if not tells_instruction_loads():
        return [*lines, PUT_BACK if current_target() == "codex" else UNTOLD]
    if not compacted_at:
        return [*lines, "No compaction yet: what the harness loaded still stands in the context."]
    again: list[str] = []
    rest: list[str] = []
    for row in handoff.instructions(session):
        path, at = Path(str(row.get("path"))), _time(row.get("at"))
        if row.get("reason") == "compact" and at and at >= compacted_at:
            again.append(str(path))
        elif path.name not in OWN_FILES:
            rest.append(f"- {path}: bound to paths, the harness loads it again when a file under them is read.")
        else:
            try:
                text = path.read_text()
            except OSError:
                text = ""
            if text and len(text) + len(str(path)) + 8 <= room - sum(len(line) + 1 for line in rest):
                rest.append(f"### {path}\n{text.rstrip()}")
            else:
                rest.append(f"- {path}: {len(text)} characters, not printed here: read it with your read tool.")
    lines.append(f"Loaded again by the harness, {len(again)}: {', '.join(again) or 'none'}")
    return [*lines, "Not loaded again:", *rest] if rest else lines


def _state(state: dict[str, Any], data: Path, room: int) -> list[str]:
    left: dict[str, int] = {}
    text = json.dumps(state, indent=1, ensure_ascii=False)
    while len(text) > room:
        key = max(session_primitives.LISTS, key=lambda name: len(json.dumps(state.get(name) or [])))
        if not state.get(key):
            break
        rows = state[key]
        state[key] = rows[1:] if key in session_primitives.KEPT else rows[:-1]
        left[key] = left.get(key, 0) + 1
        text = json.dumps(state, indent=1, ensure_ascii=False)
    out = ", ".join(f"{count} of `{key}`" for key, count in left.items())
    if len(text) > room:
        return [text[: max(room, 0)], f"Cut here: read the state in {data}."]
    return [text, f"Left out of this print, read them in {data}: {out}."] if left else [text]


def _fit(lines: list[str], room: int, data: Path) -> list[str]:
    kept: list[str] = []
    for line in lines:
        if sum(len(held) + 1 for held in kept) + len(line) > room - 120:
            return [*kept, f"The rest stands under `instructions` in {data}."]
        kept.append(line)
    return kept


def brief(session: str, cwd: str, environ: Mapping[str, str]) -> str | None:
    found = handoff.own_pair(session, cwd, environ)
    if not found:
        return None
    data, markdown = found
    doc = handoff.refresh(data)
    rows: list[dict[str, Any]] = doc.get("compactions") or []
    made = [row for row in rows if handoff.happened(row)]
    waiting = [row for row in rows if not handoff.happened(row)]
    last = made[-1] if made else {}
    said = "No compaction is recorded yet."
    if last:
        said = LAST.format(**{key: last.get(key) for key in ("confirmed_at", "trigger", "context_tokens_at_cut", "at")})
    if waiting:
        said += PREPARED.format(count=len(waiting), at=waiting[-1].get("at"))
    state = {key: value for key, value in doc.items() if key not in ("orders", "instructions")}
    state["compactions"] = rows[-SHOWN_COMPACTIONS:]
    lines = [
        f"Compaction handoff of session {session}. {said}",
        *_markdown(markdown),
        handoff.MAP,
        *_orders(doc, data),
        f"## State the hooks keep, {data}",
    ]
    lines += _state(state, data, BUDGET - INSTRUCTIONS_ROOM - sum(len(line) + 1 for line in lines))
    room = BUDGET - sum(len(line) + 1 for line in lines)
    files = _fit(_instruction_files(session, _time(last.get("at")), room), room, data)
    return "\n".join([*lines, *files])[:BUDGET]
