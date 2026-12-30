"""Hook deliveries, banner characters and tool calls in Claude and Codex session transcripts."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple, cast

from hooks.context.quota_usage import BANNER_TITLE

HOOK_OUTPUT = frozenset({"hook_additional_context", "hook_success"})
COMPACTED = "compact_boundary"
GROUPS: tuple[str, ...] = ("banner", "enforcement", "quota", "tool memory", "inbox", "doctrine", "connector")
CALLS = frozenset({"function_call", "local_shell_call", "custom_tool_call"})
HEADING = re.compile(rf"^=== .+? ===[ \t]*$|^\[?QUOTA [A-Z]|^{re.escape(BANNER_TITLE)}$")


class Tally(NamedTuple):
    deliveries: int = 0
    characters: int = 0
    repeats: int = 0
    repeated: int = 0

    def plus(self, characters: int, again: bool) -> Tally:
        more = (1, characters, int(again), characters if again else 0)
        return Tally(*(mine + new for mine, new in zip(self, more)))


def _row(line: str) -> dict[str, Any]:
    try:
        row: object = json.loads(line)
    except ValueError:
        return {}
    return cast(dict[str, Any], row) if isinstance(row, dict) else {}


def _mapping(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item if isinstance(item, str) else str(cast(dict[str, Any], item).get("text", ""))
            for item in cast(list[object], content)
            if isinstance(item, (str, dict))
        )
    return ""


def _delivered(row: dict[str, Any]) -> tuple[str, str] | None:
    if row.get("type") == "attachment":
        attachment = _mapping(row.get("attachment"))
        if attachment.get("type") not in HOOK_OUTPUT:
            return None
        text = _text(attachment.get("content"))
        return (str(attachment.get("hookEvent") or "unknown"), text) if text.strip() else None
    item = _mapping(row.get("payload"))
    if row.get("type") != "response_item":
        return None
    if item.get("type") != "message" or item.get("role") not in ("system", "developer"):
        return None
    text = _text(item.get("content"))
    marker = re.search(r"(?m)^=== CONTEXT INJECTION ===", text)
    return ("Codex", text[marker.start() :]) if marker else None


def _group(heading: str) -> str:
    if heading.rstrip("\r\n") == BANNER_TITLE:
        return "quota"
    title = heading.strip("= []\r\n").lower().replace("_", " ").replace("-", " ")
    for group in GROUPS[1:]:
        if title.startswith(group):
            return group
    return "banner"


def _scan(lines: Iterable[str]) -> tuple[dict[str, Tally], dict[str, int], int, str]:
    tallies: dict[str, Tally] = {}
    groups = dict.fromkeys(GROUPS, 0)
    seen: set[tuple[str, str]] = set()
    calls, session = 0, ""
    for row in map(_row, lines):
        item = _mapping(row.get("payload"))
        if row.get("subtype") == COMPACTED or row.get("type") == "compacted":
            seen.clear()
        if row.get("type") == "session_meta":
            session = str(item.get("id") or session)
        session = str(row.get("sessionId") or session)
        if row.get("type") == "response_item" and item.get("type") in CALLS:
            calls += 1
        message = _mapping(row.get("message"))
        if row.get("type") == "assistant":
            content = message.get("content")
            if isinstance(content, list):
                calls += sum(_mapping(block).get("type") == "tool_use" for block in cast(list[object], content))
        if (delivered := _delivered(row)) is None:
            continue
        event, text = delivered
        tallies[event] = tallies.get(event, Tally()).plus(len(text), delivered in seen)
        seen.add(delivered)
        group = "banner"
        for line in text.splitlines(keepends=True):
            if HEADING.match(line.rstrip("\r\n")):
                group = _group(line)
            groups[group] += len(line)
    return tallies, groups, calls, session


def measure(lines: Iterable[str]) -> dict[str, Tally]:
    """Per hook event, what one session was given; a text given before counts as repeated until a compaction."""
    return _scan(lines)[0]


def _line(label: str, tally: Tally) -> str:
    return (
        f"  {label:<20}{tally.deliveries:>6} deliveries {tally.characters:>9} characters"
        f" {tally.repeats:>5} repeats {tally.repeated:>9} repeated characters"
    )


def _resolve(source: Path) -> Path:
    from hooks import config
    from hooks.targets import codex_home

    source = source.expanduser()
    if source.is_file():
        return source
    session = str(source)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", session):
        raise FileNotFoundError(f"Transcript not found: {source}")
    roots = {
        Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser(),
        codex_home(),
        Path.home() / ".claude",
        Path.home() / ".codex",
    }
    patterns = (
        f"projects/*/{session}.jsonl",
        f"sessions/*/*/*/rollout-*-{session}.jsonl",
        f"archived_sessions/rollout-*-{session}.jsonl",
        f"accounts/*/sessions/*/*/*/rollout-*-{session}.jsonl",
    )
    candidates = {path for root in roots for pattern in patterns for path in root.glob(pattern) if path.is_file()}
    state = Path(config.AGENTIHOOKS_HOME)
    for folder in ("profiles", "cx"):
        for pattern in patterns[:3]:
            candidates.update(path for path in (state / folder).glob(f"**/{pattern}") if path.is_file())
    if not candidates:
        raise FileNotFoundError(f"No transcript found for session: {session}")
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, str(path)))


def _summary(source: Path) -> dict[str, Any]:
    from hooks.context.instructions_loaded import totals

    path = _resolve(source)
    with path.open(encoding="utf-8", errors="replace") as lines:
        events, groups, calls, session = _scan(lines)
    session = session or path.stem
    whole = Tally(*(sum(column) for column in zip(*events.values()))) if events else Tally()
    return {
        "transcript": str(path),
        "session_id": session,
        "events": {event: tally._asdict() for event, tally in sorted(events.items())},
        "groups": groups,
        "tool_calls": calls,
        "total": whole._asdict(),
        "instructions": {
            reason: {"files": files, "characters": characters}
            for reason, (files, characters) in sorted(totals(session).items())
        },
    }


def _report(summary: dict[str, Any]) -> list[str]:
    out = [summary["transcript"]]
    out.extend(_line(event, Tally(**tally)) for event, tally in summary["events"].items())
    out.append(_line("total", Tally(**summary["total"])))
    out.extend(f"  {group}: {characters} characters" for group, characters in summary["groups"].items())
    out.append(f"  tool calls: {summary['tool_calls']}")
    for reason, tally in summary["instructions"].items():
        out.append(f"  instructions by {reason}: {tally['files']} files {tally['characters']} characters")
    return out


def report(path: Path) -> tuple[list[str], int]:
    """The printed measure of one transcript and how many of its deliveries repeated an earlier one."""
    summary = _summary(path)
    return _report(summary), summary["total"]["repeats"]


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("transcript", type=Path, nargs="+", help="Claude or Codex transcript path or session id")
    parser.add_argument("--json", action="store_true", help="Print structured measurements")
    parser.add_argument("--max-repeated", type=int, help="Exit 1 when a session repeats more deliveries than this")


def main(args: argparse.Namespace) -> int:
    limit, code = cast("int | None", args.max_repeated), 0
    sessions: list[dict[str, Any]] = []
    for source in cast(list[Path], args.transcript):
        try:
            summary = _summary(source)
        except OSError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        sessions.append(summary)
        if not args.json:
            print("\n".join(_report(summary)))
        repeats = summary["total"]["repeats"]
        if limit is not None and repeats > limit:
            print(
                f"FAULT: {source} repeats {repeats} deliveries, over {limit}",
                file=sys.stderr if args.json else sys.stdout,
            )
            code = 1
    if args.json:
        print(json.dumps({"sessions": sessions}, ensure_ascii=False))
    return code
