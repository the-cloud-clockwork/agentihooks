"""agentihooks doctrine use: what sessions read on demand, by MCP component, from Claude and Codex transcripts.

A session counts when its first row is no older than --since. A call to a reading tool of our own, or the shell
command that stood for one, is counted as old and turns the exit code to 1.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

SERVER = "agentihooks"
MCP_NAME = re.compile(r"mcp__(?P<server>.+?)__(?P<tool>.+)")
OWN_READER = re.compile(r"doctrine_(?!reload$)\w+|resource_(?:list|read)|prompt_get")
OWN_COMMAND = re.compile(r"\bagentihooks\s+doctrine\s+(read|index|lookup)\b")
LISTS = frozenset({"list_resources", "ListMcpResourcesTool", "list_mcp_resources"})
READS = frozenset({"read_resource", "ReadMcpResourceTool", "read_mcp_resource"})
TEMPLATE_LISTS = frozenset({"list_mcp_resource_templates"})
PROMPTS = frozenset({"list_prompts", "get_prompt"})
SHELLS = frozenset({"Bash", "shell", "exec_command", "local_shell_call"})
TEMPLATED = ("doctrine://docs/", "doctrine://assets/")
SUBAGENTS = "subagents"
CODEX_CALLS = frozenset({"function_call", "local_shell_call", "custom_tool_call"})
PATTERNS = (
    "projects/*/*.jsonl",
    "projects/*/*/subagents/*.jsonl",
    "sessions/*/*/*/rollout-*.jsonl",
    "accounts/*/sessions/*/*/*/rollout-*.jsonl",
)
Call = tuple[str, dict[str, Any]]


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    row: object = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield cast(dict[str, Any], row)
    except OSError:
        return


def _moment(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _arguments(raw: object) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {"command": raw}
    return _mapping(raw)


def _calls(row: dict[str, Any]) -> Iterator[Call]:
    """The tool calls of one transcript row, Claude's or Codex's, as the name and the arguments."""
    if row.get("type") == "assistant":
        content = _mapping(row.get("message")).get("content")
        for block in cast(list[object], content) if isinstance(content, list) else []:
            item = _mapping(block)
            if item.get("type") == "tool_use":
                yield str(item.get("name") or ""), _mapping(item.get("input"))
    payload = _mapping(row.get("payload"))
    if row.get("type") == "response_item" and payload.get("type") in CODEX_CALLS:
        arguments = _arguments(payload.get("arguments") or payload.get("input") or payload.get("action"))
        yield str(payload.get("name") or payload.get("type") or ""), arguments


def _command(arguments: dict[str, Any]) -> str:
    command = arguments.get("command") or arguments.get("cmd") or ""
    return " ".join(map(str, command)) if isinstance(command, list) else str(command)


def _component(name: str, arguments: dict[str, Any]) -> tuple[str, str] | None:
    """The component a call belongs to and the name it is counted under; None for a call that reads nothing of ours."""
    named = MCP_NAME.fullmatch(name)
    server = named["server"] if named else str(arguments.get("server") or SERVER)
    tool = named["tool"] if named else name
    if tool in SHELLS:
        found = OWN_COMMAND.search(_command(arguments))
        return ("old", f"command doctrine {found[1]}") if found else None
    if server != SERVER:
        return None
    if OWN_READER.fullmatch(tool):
        return "old", tool
    if tool in TEMPLATE_LISTS:
        return "templates", tool
    if tool in LISTS:
        return "resources", tool
    if tool in READS:
        address = str(arguments.get("uri") or "")
        return ("templates" if "?" in address or address.startswith(TEMPLATED) else "resources"), tool
    return ("prompts", tool) if tool in PROMPTS else None


def _started(path: Path) -> datetime | None:
    """When the session of a transcript began; a sub agent's file takes the start of the session that ran it."""
    own = path.parent.parent.with_suffix(".jsonl") if path.parent.name == SUBAGENTS else path
    return next((found for row in _rows(own) if (found := _moment(row.get("timestamp")))), None)


def transcripts(roots: Iterable[Path], since: datetime) -> list[Path]:
    """The transcript files under *roots* written since *since*; an older file holds no session started after it."""
    found = {path for root in roots for pattern in PATTERNS for path in root.glob(pattern)}
    return sorted(path for path in found if path.is_file() and path.stat().st_mtime >= since.timestamp())


def count(paths: Iterable[Path], since: datetime) -> dict[str, Any]:
    """The sessions started since *since* and their reading calls by component and name."""
    calls: dict[str, Counter[str]] = {key: Counter() for key in ("old", "resources", "templates", "prompts")}
    sessions = 0
    for path in paths:
        started = _started(path)
        if started is None or started < since:
            continue
        sessions += path.parent.name != SUBAGENTS
        for row in _rows(path):
            for name, arguments in _calls(row):
                if (found := _component(name, arguments)) is not None:
                    calls[found[0]][found[1]] += 1
    totals = {key: sum(counter.values()) for key, counter in calls.items()}
    every = sum(totals.values())
    share = {key: round(100 * total / every, 1) if every else 0.0 for key, total in totals.items()}
    return {
        "since": since.isoformat(),
        "sessions": sessions,
        "calls": {key: dict(sorted(counter.items())) for key, counter in calls.items()},
        "totals": totals,
        "percent": share,
    }


def default_roots() -> list[Path]:
    from hooks.targets import codex_home

    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    return list(dict.fromkeys([claude, Path.home() / ".claude", codex_home(), Path.home() / ".codex"]))


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", required=True, help="Count sessions started at or after this time, ISO 8601")
    parser.add_argument("--root", type=Path, action="append", help="A Claude or Codex home to read; repeatable")


def main(args: argparse.Namespace) -> int:
    since = _moment(args.since)
    if since is None:
        raise SystemExit(f"--since {args.since!r} is no ISO 8601 time")
    report = count(transcripts(args.root or default_roots(), since), since)
    print(json.dumps(report, indent=2))
    return 1 if report["totals"]["old"] else 0
