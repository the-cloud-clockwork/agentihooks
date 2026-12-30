"""What a write would leave: each file a Write, Edit, MultiEdit or Codex patch touches, before and after it."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from hooks.context import codex_patch

TOOLS = ("Write", "Edit", "MultiEdit")


@dataclass(frozen=True)
class Written:
    path: Path
    before: str
    after: str


@dataclass
class _Operation:
    action: str
    path: str
    moved: str = ""
    lines: list[str] = field(default_factory=list[str])


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _operations(patch: str) -> Iterator[_Operation]:
    current: _Operation | None = None
    for line in patch.splitlines():
        header = codex_patch.FILE.match(line.strip())
        if header is None:
            if current and line.strip() != codex_patch.END:
                current.lines.append(line)
        elif header.group(1) == codex_patch.MOVE:
            if current:
                current.moved = header.group(2).strip()
        else:
            if current:
                yield current
            current = _Operation(header.group(1), header.group(2).strip())
    if current:
        yield current


def _patched(patch: str, root: Path) -> dict[Path, str]:
    """The files a patch leaves, its operations played in order; one that does not fit is skipped, as Codex refuses it."""
    left: dict[Path, str] = {}
    for step in _operations(patch):
        path = root / step.path
        if step.action == "Add File":
            after = codex_patch.side(step.lines, "+")
        elif step.action == "Delete File":
            after = ""
        else:
            after = codex_patch.applied(left[path] if path in left else read(path), step.lines)
        if after is None:
            continue
        if step.moved:
            left[path] = ""
            path = root / step.moved
        left[path] = after
    return left


def _edited(text: str, edit: Mapping[str, Any]) -> str:
    old, new = str(edit.get("old_string") or ""), str(edit.get("new_string") or "")
    if not old:
        return text or new
    return text.replace(old, new, -1 if edit.get("replace_all") else 1)


def results(payload: Mapping[str, Any]) -> list[Written]:
    """Every file the call would write, with its text on disk and the text the call leaves."""
    tool_name = payload.get("tool_name")
    tool_input = cast(dict[str, Any], payload.get("tool_input") or {})
    root = Path(str(payload.get("cwd") or "."))
    if tool_name not in TOOLS:
        return []
    if patch := codex_patch.body(tool_input):
        return [Written(path, read(path), after) for path, after in _patched(patch, root).items()]
    if not tool_input.get("file_path"):
        return []
    path = root / str(tool_input["file_path"])
    before = after = read(path)
    if tool_name == "Write":
        after = str(tool_input.get("content") or "")
    else:
        edits = (
            cast(list[Mapping[str, Any]], tool_input.get("edits") or []) if tool_name == "MultiEdit" else [tool_input]
        )
        for edit in edits:
            after = _edited(after, edit)
    return [Written(path, before, after)]
