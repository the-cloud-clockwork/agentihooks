"""What hooks added to a session, measured on its transcript.

    agentihooks profile injections TRANSCRIPT... [--max-repeated N]

Only the rows Claude Code writes for a hook's own output count. A banner quoted in a prompt, a tool result or an answer
sits in another kind of row, so it is never counted. The instruction files loaded after the start come from the
session's injection trace, because the transcript does not name them.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple, cast

HOOK_OUTPUT = frozenset({"hook_additional_context", "hook_success"})
COMPACTED = "compact_boundary"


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


def _delivered(row: dict[str, Any]) -> tuple[str, str] | None:
    """The event and text of a hook's output row, None for every other row and for an output without text."""
    attachment = cast(dict[str, Any], row.get("attachment") or {})
    if row.get("type") != "attachment" or attachment.get("type") not in HOOK_OUTPUT:
        return None
    content = attachment.get("content") or ""
    text = content if isinstance(content, str) else "\n".join(map(str, cast(list[object], content)))
    return (str(attachment.get("hookEvent") or "unknown"), text) if text.strip() else None


def measure(lines: Iterable[str]) -> dict[str, Tally]:
    """Per hook event, what one session was given; a text given before counts as repeated until a compaction."""
    tallies: dict[str, Tally] = {}
    seen: set[tuple[str, str]] = set()
    for row in map(_row, lines):
        if row.get("subtype") == COMPACTED:
            seen.clear()
        if (delivered := _delivered(row)) is None:
            continue
        event, text = delivered
        tallies[event] = tallies.get(event, Tally()).plus(len(text), delivered in seen)
        seen.add(delivered)
    return tallies


def _line(label: str, tally: Tally) -> str:
    return (
        f"  {label:<20}{tally.deliveries:>6} deliveries {tally.characters:>9} characters"
        f" {tally.repeats:>5} repeats {tally.repeated:>9} repeated characters"
    )


def report(path: Path) -> tuple[list[str], int]:
    """The printed measure of one transcript and how many of its deliveries repeated an earlier one."""
    from hooks.context.instructions_loaded import totals

    with path.open(encoding="utf-8", errors="replace") as lines:
        tallies = measure(lines)
    whole = Tally(*(sum(column) for column in zip(*tallies.values()))) if tallies else Tally()
    out = [str(path), *(_line(event, tally) for event, tally in sorted(tallies.items())), _line("total", whole)]
    for reason, (files, characters) in sorted(totals(path.stem).items()):
        out.append(f"  instructions by {reason}: {files} files {characters} characters")
    return out, whole.repeats


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("transcript", type=Path, nargs="+", help="Claude Code session transcript to measure")
    parser.add_argument("--max-repeated", type=int, help="Exit 1 when a session repeats more deliveries than this")


def main(args: argparse.Namespace) -> int:
    limit, code = cast("int | None", args.max_repeated), 0
    for path in cast(list[Path], args.transcript):
        try:
            lines, repeats = report(path)
        except OSError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print("\n".join(lines))
        if limit is not None and repeats > limit:
            print(f"FAULT: {path} repeats {repeats} deliveries, over {limit}")
            code = 1
    return code
