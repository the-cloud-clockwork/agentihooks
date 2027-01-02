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
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import tree_sitter_bash
import tree_sitter_javascript
from tree_sitter import Language, Node, Parser

from hooks.context._strip import shell_texts
from hooks.observability import transcript

SERVER = "agentihooks"
OWN_READER = re.compile(r"doctrine_(?!reload$)\w+|resource_(?:list|read)|prompt_get|project_rules_read")
OWN_COMMAND = re.compile(r"\bagentihooks\s+doctrine\s+(read|index|lookup)\b")
PLAIN_WORDS = frozenset({"command_name", "word"})
QUOTED = "\0"
PRINTERS = frozenset({"echo", "printf"})
READER_MARKER = re.compile(
    r"\bdoctrine\b|doctrine_(?!reload\b)\w+|resource_(?:list|read)|prompt_get|project_rules_read"
)
LISTS = frozenset({"list_resources", "ListMcpResourcesTool", "list_mcp_resources"})
READS = frozenset({"read_resource", "ReadMcpResourceTool", "read_mcp_resource"})
TEMPLATE_LISTS = frozenset({"list_mcp_resource_templates", "list_resource_templates", "ListMcpResourceTemplatesTool"})
PROMPTS = frozenset({"list_prompts", "get_prompt"})
SHELLS = frozenset({"Bash", "shell", "exec_command", "local_shell_call"})
TEMPLATED = ("doctrine://docs/", "doctrine://assets/", "project://rules/")
SUBAGENTS = "subagents"
CODEX_CALLS = frozenset({"function_call", "local_shell_call", "custom_tool_call"})
PATTERNS = (
    "projects/*/*.jsonl",
    "projects/*/*/subagents/*.jsonl",
    "sessions/*/*/*/rollout-*.jsonl",
    "accounts/*/sessions/*/*/*/rollout-*.jsonl",
    "archived_sessions/rollout-*.jsonl",
)
UNREAD = "_unread"
Call = tuple[str, dict[str, Any]]


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _mcp_name(name: str) -> tuple[str, str] | None:
    if not name.startswith("mcp__"):
        return None
    server, separator, tool = name[5:].partition("__")
    return (server, tool) if server and separator and tool else None


def _rows(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open("rb") as lines:
            for line in lines:
                try:
                    row = json.loads(line.decode("utf-8"))
                except (ValueError, UnicodeError):
                    yield {UNREAD: True}
                    continue
                yield cast(dict[str, Any], row) if isinstance(row, dict) else {UNREAD: True}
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


def _template(node: Node) -> str:
    pieces: list[str] = []
    for child in node.named_children:
        if child.type == "string_fragment":
            pieces.append(_text(child))
        elif child.type == "escape_sequence":
            pieces.append(str(ast.literal_eval(f'"{_text(child)}"')))
        else:
            raise ValueError("Dynamic template")
    return "".join(pieces)


def _literal(node: Node) -> Any:
    if node.type == "template_string":
        return _template(node)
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


def _relevant(name: str) -> bool:
    named = _mcp_name(name)
    if named:
        return named[0] == SERVER and (
            bool(OWN_READER.fullmatch(named[1])) or named[1] in LISTS | READS | TEMPLATE_LISTS | PROMPTS
        )
    return name in LISTS | READS | TEMPLATE_LISTS | PROMPTS | SHELLS | {"exec", "functions.exec"}


def _named_component(name: str) -> bool:
    named = _mcp_name(name)
    return bool(named and named[0] == SERVER and named[1] not in READS)


def _nested_call(node: Node) -> Iterator[Call]:
    name = _tool_name(node)
    if name is None or not _relevant(name):
        return
    parent = node.parent
    if parent is None or parent.type != "call_expression" or parent.child_by_field_name("function") != node:
        raise ValueError("Indirect tool call")
    if _named_component(name):
        yield name, {}
        return
    arguments = parent.child_by_field_name("arguments")
    values = [child for child in arguments.named_children if child.type != "comment"] if arguments else []
    given = _literal(values[0]) if values else _mapping(None)
    yield from _decoded(name, given)


def _unsupported_tools_reference(node: Node) -> bool:
    if node.type != "identifier" or _text(node) != "tools":
        return False
    parent = node.parent
    return parent is None or parent.type not in {"member_expression", "subscript_expression"}


def _shell_without_marker(node: Node, marked: bool) -> bool:
    if marked:
        return False
    try:
        return _tool_name(node) in SHELLS
    except (ValueError, SyntaxError):
        return False


def _nested(program: str) -> Iterator[Call]:
    root = _javascript().parse(program.encode("utf-8")).root_node
    marked = READER_MARKER.search(program) is not None
    if root.has_error:
        yield UNREAD, {"reason": "invalid javascript"}
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(reversed(node.named_children))
        if _unsupported_tools_reference(node):
            yield UNREAD, {"reason": "indirect tool reference"}
        if node.type not in {"member_expression", "subscript_expression"}:
            continue
        try:
            yield from _nested_call(node)
        except (ValueError, SyntaxError):
            if not _shell_without_marker(node, marked):
                yield UNREAD, {"reason": "dynamic tool call"}


def _decoded(name: str, raw: object) -> Iterator[Call]:
    if name in {"exec", "functions.exec"}:
        if isinstance(raw, str):
            yield from _nested(raw)
        else:
            yield UNREAD, {"reason": "missing javascript"}
        return
    if not _relevant(name):
        return
    if _named_component(name):
        yield name, {}
        return
    try:
        given = _arguments(raw)
    except ValueError:
        if name in SHELLS and isinstance(raw, str):
            given = {"command": raw}
        else:
            yield UNREAD, {"reason": "invalid tool arguments", "tool": name}
            return
    if name in LISTS | READS | TEMPLATE_LISTS | PROMPTS and not given.get("server"):
        yield UNREAD, {"reason": "missing server", "tool": name}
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
    return " ".join(map(str, cast(list[object], command))) if isinstance(command, list) else str(command)


@functools.cache
def _bash() -> Parser:
    return Parser(Language(tree_sitter_bash.language()))


def _old_commands(line: str) -> Iterator[str]:
    """Each old doctrine command a shell line runs: the plain words of a command, or of a text a shell of the line
    runs. The words inside a quoted text or a heredoc, or printed by echo or printf, are no call. A text that does
    not parse is searched whole."""
    for text in (line, *shell_texts(line)):
        for words in _run_words(text):
            yield from (match[1] for match in OWN_COMMAND.finditer(words))


def _run_words(text: str) -> Iterator[str]:
    root = _bash().parse(text.encode()).root_node
    if root.has_error:
        yield text
        return
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type == "command" and _text(node.child_by_field_name("name")) not in PRINTERS:
            yield " ".join(_text(part) if part.type in PLAIN_WORDS else QUOTED for part in node.named_children)


def _component(name: str, arguments: dict[str, Any]) -> tuple[str, str] | None:
    """The component a call belongs to and the name it is counted under; None for a call that reads nothing of ours."""
    named = _mcp_name(name)
    server = named[0] if named else str(arguments.get("server") or SERVER)
    tool = named[1] if named else name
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


def _components(name: str, arguments: dict[str, Any]) -> Iterator[tuple[str, str]]:
    if name in SHELLS:
        for found in _old_commands(_command(arguments)):
            yield "old", f"command doctrine {found}"
    elif (component := _component(name, arguments)) is not None:
        yield component


def _started(path: Path) -> datetime | None:
    own = path.parent.parent.with_suffix(".jsonl") if path.parent.name == SUBAGENTS else path
    return next((found for row in _rows(own) if (found := _moment(row.get("timestamp")))), None)


def transcripts(roots: Iterable[Path], since: datetime) -> list[Path]:
    found: set[Path] = set()
    for given in roots:
        root = given.expanduser()
        if not root.is_dir():
            found.add(root.resolve())
            continue
        try:
            found.update(path.resolve() for pattern in PATTERNS for path in root.glob(f"**/{pattern}"))
        except OSError:
            found.add(root.resolve())
    return sorted(found)


def _unknown_start(path: Path) -> bool:
    return any(True for row in _rows(path) for _ in _calls(row))


def _session(path: Path) -> str:
    for row in _rows(path):
        if row.get("type") == "session_meta" and (native := _mapping(row.get("payload")).get("id")):
            return f"codex:{native}"
        if native := row.get("sessionId"):
            return f"claude:{native}"
    return str(path)


def _file_calls(path: Path, stream: str, seen: set[tuple[str, str, int]]) -> Iterator[tuple[int, list[Call]]]:
    occurrences: Counter[str] = Counter()
    for line, row in enumerate(_rows(path), 1):
        calls = list(_calls(row))
        if not calls:
            continue
        identity = cast(Callable[[dict[str, Any]], str], transcript.record_id)(row)
        occurrences[identity] += 1
        key = (stream, identity, occurrences[identity])
        if key in seen:
            continue
        seen.add(key)
        yield line, calls


def _tally(calls: dict[str, Counter[str]], parsed: list[Call]) -> set[str]:
    reasons: set[str] = set()
    for name, arguments in parsed:
        if name == UNREAD:
            reasons.add(str(arguments.get("reason", "invalid record")))
        else:
            for component, tool in _components(name, arguments):
                calls[component][tool] += 1
    return reasons


def count(paths: Iterable[Path], since: datetime) -> dict[str, Any]:
    calls: dict[str, Counter[str]] = {key: Counter() for key in ("old", "resources", "templates", "prompts")}
    sessions: set[str] = set()
    seen: set[tuple[str, str, int]] = set()
    unread: list[dict[str, Any]] = []
    for path in paths:
        started = _started(path)
        if started is None:
            if _unknown_start(path):
                unread.append({"file": str(path), "row": 1, "reason": "unknown session start"})
            continue
        if started < since:
            continue
        session = _session(path)
        sidechain = path.parent.name == SUBAGENTS
        if not sidechain:
            sessions.add(session)
        stream = f"{session}:{path.stem}" if sidechain else session
        for line, parsed in _file_calls(path, stream, seen):
            reasons = _tally(calls, parsed)
            if reasons:
                unread.append({"file": str(path), "row": line, "reason": ", ".join(sorted(reasons))})
    totals = {key: sum(counter.values()) for key, counter in calls.items()}
    every = sum(totals.values())
    share = {key: round(100 * total / every, 1) if every else 0.0 for key, total in totals.items()}
    return {
        "since": since.isoformat(),
        "sessions": len(sessions),
        "unread": len(unread),
        "unread_rows": unread,
        "calls": {key: dict(sorted(counter.items())) for key, counter in calls.items()},
        "totals": totals,
        "percent": share,
    }


def default_roots() -> list[Path]:
    from hooks.targets import codex_home

    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    state = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks").expanduser()
    seats = [folder for folder in (state / "cx", state / "claude-ai", state / "profiles") if folder.is_dir()]
    return list(dict.fromkeys([claude, Path.home() / ".claude", codex_home(), Path.home() / ".codex", *seats]))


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
