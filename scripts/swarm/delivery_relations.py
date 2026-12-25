"""The repository names and relative files a task may name as its delivery."""

import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

REPOSITORY = re.compile(r"[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def area(value: str) -> str:
    path = PurePosixPath(value)
    return "" if path.is_absolute() or ".." in path.parts else path.as_posix().rstrip("/")


def select(rows: Sequence[Mapping[str, Any]], task_id: str) -> list[Mapping[str, Any]]:
    """The task alone: a merge queue of an earlier release still asks for its siblings, and none holds it."""
    return [row for row in rows if row["id"] == task_id]


def validate(fields: Mapping[str, Any]) -> None:
    if any(not REPOSITORY.fullmatch(value) for value in fields.get("repository_ids", [])):
        raise ValueError("repository_ids must name a host, owner and repository without credentials")
    if any(not area(value) or area(value) == "." for value in fields.get("intended_files", [])):
        raise ValueError("intended_files must name relative files without parent traversal")
