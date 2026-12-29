"""Memory and liveness of one shared MCP daemon with many connected sessions."""

from __future__ import annotations

import threading
from typing import NamedTuple

LEVELS: tuple[int, ...] = ()
REQUESTS = 0
BUDGET_MB = 0


class Reading(NamedTuple):
    mode: str
    sessions: int
    requests: int
    p95_ms: float
    memory_mb: float | None
    healthy: int
    asked: int


def p95(spent: list[float]) -> float:
    raise NotImplementedError


def soak(port: int, least: int, loaded: threading.Event) -> tuple[int, int]:
    raise NotImplementedError


def measure() -> list[Reading]:
    raise NotImplementedError


def faults(reading: Reading) -> list[str]:
    raise NotImplementedError


def report(readings: list[Reading]) -> str:
    raise NotImplementedError


def main() -> int:
    raise NotImplementedError
