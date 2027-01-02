"""Live check that the installed deploy guard and page text finder read a long hostile line in time that grows evenly."""

import time
from collections.abc import Callable
from typing import Any, cast

from hooks.context import kubectl_mutation_guard as guard
from hooks.filters.finders import string_literals

HELM_REPEATS = 500
PLACEHOLDER_REPEATS = 2_000
PLACEHOLDER_PARTS = ("{", "{a ", "{['", "{a}")
LONGER = 4
EVEN_GROWTH = 8
ROUNDS = 7


def _taken(read: Callable[[str], object], text: str) -> int:
    started = time.thread_time_ns()
    read(text)
    return time.thread_time_ns() - started


def _reads_evenly(read: Callable[[str], object], line: Callable[[int], str], repeats: int) -> bool:
    short, long = line(repeats), line(LONGER * repeats)
    pairs = [(_taken(read, short), _taken(read, long)) for _ in range(ROUNDS)]
    return min(took for _, took in pairs) < EVEN_GROWTH * min(took for took, _ in pairs)


def _helm_line(repeats: int) -> str:
    return "helm x " * repeats + "'"


def _page_line(part: str) -> Callable[[int], str]:
    return lambda repeats: "<p>{" + part * repeats + "</p>"


def _find(source: str) -> object:
    return cast(Any, string_literals).find(source, "page.html", "Write")


def long_lines_read_evenly() -> bool:
    """Whether four times the unreadable helm command or page placeholder takes less than eight times as long."""
    return _reads_evenly(guard.check_kubectl_mutation_command, _helm_line, HELM_REPEATS) and all(
        _reads_evenly(_find, _page_line(part), PLACEHOLDER_REPEATS) for part in PLACEHOLDER_PARTS
    )
