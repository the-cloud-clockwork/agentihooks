from collections.abc import Mapping, Sequence
from typing import Any

MAX_FILES = 20
FENCE: tuple[str, ...] = ()


def owner(task_id: str, rows: Mapping[str, Mapping[str, Any]]) -> str:
    raise NotImplementedError


def intended(rows: Sequence[Mapping[str, Any]]) -> set[str] | None:
    raise NotImplementedError


def claim_view(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    raise NotImplementedError


class ClaimRows(dict[str, dict[str, Any]]):
    admitted: set[str]


def held(task: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> bool:
    raise NotImplementedError


def scope(group: Sequence[dict[str, Any]], known: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]] | None:
    raise NotImplementedError


def fence(row: Mapping[str, Any]) -> dict[str, Any]:
    raise NotImplementedError


def fenced(rows: Sequence[Mapping[str, Any]], expected: Mapping[str, Any]) -> bool:
    raise NotImplementedError
