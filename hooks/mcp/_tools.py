"""How a category registers a tool: its body runs off the event loop, it answers one text, and a reader says so."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Mapping, Set
from typing import Any, ParamSpec

import anyio.to_thread

P = ParamSpec("P")
READS = {"readOnlyHint": True}


def off_loop(function: Callable[P, str]) -> Callable[P, Awaitable[str]]:
    """The same function for a caller on the event loop: a thread runs it, with the caller's context."""

    @functools.wraps(function)
    async def run(*args: P.args, **kwargs: P.kwargs) -> str:
        return await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs))

    return run


def tool(
    mcp: Any,
    *,
    reads: bool = False,
    name: str | None = None,
    meta: Mapping[str, Any] | None = None,
    tags: Set[str] = frozenset(),
    version: str | None = None,
) -> Callable[[Callable[P, str]], Callable[P, str]]:
    """Register a function that blocks as an asynchronous tool; reads marks it as changing nothing.

    A tool whose arguments or answer change for its callers keeps the old function as version 1 beside version 2: the
    highest version is served, an older one to a call that pins it. A name has a version on each of its tools or on none.
    """

    def register(function: Callable[P, str]) -> Callable[P, str]:
        marks = READS if reads else None
        kept = {"meta": dict(meta) if meta else None, "tags": set(tags) or None, "version": version}
        mcp.tool(name=name, output_schema=None, annotations=marks, **kept)(off_loop(function))
        return function

    return register
