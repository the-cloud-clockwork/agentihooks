"""The patch text of a Codex apply_patch call, and what its hunks make of a file."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

START = "*** Begin Patch"
END = "*** End Patch"
FILE = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$")
MOVE = "Move to"


def body(tool_input: Mapping[str, Any]) -> str:
    """The patch a normalized Codex edit carries, or nothing for any other edit."""
    new = str(tool_input.get("new_string"))
    return new if "old_string" not in tool_input and new.lstrip().startswith(START) else ""


def side(lines: list[str], sign: str) -> str:
    """The text one side of a hunk holds: its context and the lines of *sign*."""
    return "".join(f"{line[1:]}\n" for line in lines if line[:1] in ("", " ", sign))


def _hunks(lines: list[str]) -> Iterator[tuple[str, str, str]]:
    anchor, hunk = "", list[str]()
    for line in [*lines, "@@"]:
        if line.startswith("@@"):
            if hunk:
                yield anchor, side(hunk, "-"), side(hunk, "+")
            anchor, hunk = line.removeprefix("@@").strip(), []
        else:
            hunk.append(line)


def applied(text: str, lines: list[str]) -> str | None:
    """*text* with the hunks of *lines* applied, or None when one of them does not fit it."""
    start = 0
    for anchor, old, new in _hunks(lines):
        if anchor:
            found = re.compile(rf"^[ \t]*{re.escape(anchor)}[ \t]*$", re.MULTILINE).search(text, start)
            if found is None:
                return None
            start = found.end()
        at = text.find(old, start) if old else len(text)
        if at < 0:
            return None
        text = text[:at] + new + text[at + len(old) :]
        start = at + len(new)
    return text
