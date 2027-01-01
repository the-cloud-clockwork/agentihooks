from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

COLLECTED: ContextVar[list[dict[str, Any]] | None] = ContextVar("ledger_write_parts", default=None)


@contextmanager
def collecting() -> Generator[list[dict[str, Any]]]:
    parts: list[dict[str, Any]] = []
    token = COLLECTED.set(parts)
    try:
        yield parts
    finally:
        COLLECTED.reset(token)


def add(part: dict[str, Any]) -> None:
    parts = COLLECTED.get()
    if parts is not None:
        parts.append(part)
