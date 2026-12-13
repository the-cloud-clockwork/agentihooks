from collections.abc import Mapping, Sequence
from typing import Any


def area(value: str) -> str:
    raise NotImplementedError


def index(rows: Sequence[Mapping[str, Any]]) -> object:
    raise NotImplementedError


def select(rows: Sequence[Mapping[str, Any]], subject: str) -> list[dict[str, Any]]:
    raise NotImplementedError


def validate(fields: Mapping[str, Any]) -> None:
    raise NotImplementedError
