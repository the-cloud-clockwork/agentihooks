"""agentihooks doctrine use: what sessions read on demand, by MCP component, from Claude and Codex transcripts.

A session counts when its first row is no older than --since. A call to a reading tool of our own, or the shell
command that stood for one, is counted as old and turns the exit code to 1.
"""

from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import tree_sitter_javascript
from tree_sitter import Language, Node, Parser

SERVER = "agentihooks"
MCP_NAME = re.compile(r"mcp__(?P<server>.+?)__(?P<tool>.+)")
OWN_READER = re.compile(r"doctrine_(?!reload$)\w+|resource_(?:list|read)|prompt_get")
OWN_COMMAND = re.compile(r"\bagentihooks\s+doctrine\s+(read|index|lookup)\b")
LISTS = frozenset({"list_resources", "ListMcpResourcesTool", "list_mcp_resources"})
READS = frozenset({"read_resource", "ReadMcpResourceTool", "read_mcp_resource"})
TEMPLATE_LISTS = frozenset({"list_mcp_resource_templates", "list_resource_templates", "ListMcpResourceTemplatesTool"})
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
UNREAD = "_unread"
Call = tuple[str, dict[str, Any]]


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open("rb") as lines:
            for line in lines:
                try:
                    row = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeError):
                    yield {UNREAD: True}
                    continue
                yield _mapping(row) if isinstance(row, dict) else {UNREAD: True}
    except OSError:
        yield {UNREAD: True}


def _moment(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _arguments(raw: object) -> dict[str, Any]:
    value = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(value, dict):
        raise ValueError("Tool arguments are not an object")
    return cast(dict[str, Any], value)


@functools.cache
def _javascript() -> Parser:
    return Parser(Language(tree_sitter_javascript.language()))


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8") if node is not None and node.text is not None else ""


def _literal(node: Node) -> Any:
    if node.type == "string":
        value = ast.literal_eval(_text(node))
        if isinstance(value, str):
            return value
    if node.type in {"number", "true", "false", "null"}:
        return json.loads(_text(node))
    if node.type == "object":
        result: dict[str, Any] = {}
        for pair in node.named_children:
            if pair.type == "comment":
                continue
            key, value = pair.child_by_field_name("key"), pair.child_by_field_name("value")
            if pair.type != "pair" or key is None or value is None:
                raise ValueError("Dynamic object")
            name = _literal(key) if key.type == "string" else _text(key)
            result[str(name)] = _literal(value)
        return result
    if node.type == "array":
        return [_literal(child) for child in node.named_children if child.type != "comment"]
    raise ValueError("Dynamic arguments")


def _tool_name(node: Node) -> str | None:
    if _text(node.child_by_field_name("object")) != "tools":
        return None
    if node.type == "member_expression":
        return _text(node.child_by_field_name("property"))
    if node.type == "subscript_expression":
        index = node.child_by_field_name("index")
        if index is not None and index.type == "string":
            return str(_literal(index))
    raise ValueError("Dynamic tool name")


def _nested(program: str) -> Iterator[Call]:
    root = _javascript().parse(program.encode("utf-8")).root_node
    if root.has_error:
        yield UNREAD, {}
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if node.type not in {"member_expression", "subscript_expression"}:
            continue
        try:
            name = _tool_name(node)
            if name is None:
                continue
            parent = node.parent
            if parent is None or parent.type != "call_expression" or parent.child_by_field_name("function") != node:
                raise ValueError("Indirect tool call")
            arguments = parent.child_by_field_name("arguments")
            values = [child for child in arguments.named_children if child.type != "comment"] if arguments else []
            given = _literal(values[0]) if values else {}
            yield from _decoded(name, given)
        except (ValueError, SyntaxError):
            yield UNREAD, {}


def _decoded(name: str, raw: object) -> Iterator[Call]:
    if name in {"exec", "functions.exec"}:
        if isinstance(raw, str):
            yield from _nested(raw)
        else:
            yield UNREAD, {}
        return
    try:
        given = _arguments(raw)
    except ValueError:
        if name in SHELLS and isinstance(raw, str):
            given = {"command": raw}
        else:
            yield UNREAD, {}
            return
    if name in LISTS | READS | TEMPLATE_LISTS | PROMPTS and not given.get("server"):
        yield UNREAD, {}
    else:
        yield name, given


def _calls(row: dict[str, Any]) -> Iterator[Call]:
    if row.get(UNREAD):
        yield UNREAD, {}
    if row.get("type") == "assistant":
        content = _mapping(row.get("message")).get("content")
        for block in cast(list[object], content) if isinstance(content, list) else []:
            item = _mapping(block)
            if item.get("type") == "tool_use":
                yield from _decoded(str(item.get("name") or ""), item.get("input"))
    payload = _mapping(row.get("payload"))
    if row.get("type") == "response_item" and payload.get("type") in CODEX_CALLS:
        raw = payload.get("arguments", payload.get("input", payload.get("action")))
        yield from _decoded(str(payload.get("name") or payload.get("type") or ""), raw)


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
    own = path.parent.parent.with_suffix(".jsonl") if path.parent.name == SUBAGENTS else path
    row = next(_rows(own), {})
    return _moment(row.get("timestamp"))


def transcripts(roots: Iterable[Path], since: datetime) -> list[Path]:
    found: set[Path] = set()
    for given in roots:
        root = given.expanduser()
        if not root.is_dir():
            found.add(root)
            continue
        try:
            found.update(path for pattern in PATTERNS for path in root.glob(f"**/{pattern}"))
            found.update(root.glob("archived_sessions/rollout-*.jsonl"))
        except OSError:
            found.add(root)
    return sorted(found)


def count(paths: Iterable[Path], since: datetime) -> dict[str, Any]:
    calls: dict[str, Counter[str]] = {key: Counter() for key in ("old", "resources", "templates", "prompts")}
    sessions, unread = 0, 0
    for path in paths:
        started = _started(path)
        if started is None:
            unread += 1
            continue
        if started < since:
            continue
        sessions += path.parent.name != SUBAGENTS
        for row in _rows(path):
            unread_row = False
            for name, arguments in _calls(row):
                if name == UNREAD:
                    unread_row = True
                elif (found := _component(name, arguments)) is not None:
                    calls[found[0]][found[1]] += 1
            unread += unread_row
    totals = {key: sum(counter.values()) for key, counter in calls.items()}
    every = sum(totals.values())
    share = {key: round(100 * total / every, 1) if every else 0.0 for key, total in totals.items()}
    return {
        "since": since.isoformat(),
        "sessions": sessions,
        "unread": unread,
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
    return int(bool(report["totals"]["old"] or report["unread"]))
