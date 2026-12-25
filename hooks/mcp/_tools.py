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


def tool(mcp: Any, *, reads: bool = False, **options: Any) -> Callable[[Callable[P, str]], Callable[P, str]]:
    """Register a function that blocks as an asynchronous tool; reads marks it as changing nothing."""

    def register(function: Callable[P, str]) -> Callable[P, str]:
        marks = {"annotations": READS} if reads else {}
        mcp.tool(output_schema=None, **marks, **options)(off_loop(function))
        return function

    return register
