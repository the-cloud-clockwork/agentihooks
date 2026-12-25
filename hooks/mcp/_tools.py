"""How a category registers a tool: its body runs off the event loop, it answers one text, and a reader says so."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec

P = ParamSpec("P")
READS = {"readOnlyHint": True}


def off_loop(function: Callable[P, str]) -> Callable[P, Awaitable[str]]:
    """The same function for a caller on the event loop: a thread runs it, with the caller's context."""

    @functools.wraps(function)
    async def run(*args: P.args, **kwargs: P.kwargs) -> str:
        return await asyncio.to_thread(function, *args, **kwargs)

    return run


def tool(
    mcp: Any, *, reads: bool = False, name: str | None = None, meta: dict[str, Any] | None = None
) -> Callable[[Callable[P, str]], Callable[P, str]]:
    """Register a function that blocks as an asynchronous tool; reads marks it as changing nothing."""

    def register(function: Callable[P, str]) -> Callable[P, str]:
        marks = READS if reads else None
        mcp.tool(name=name, output_schema=None, annotations=marks, meta=meta)(off_loop(function))
        return function

    return register
