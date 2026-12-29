"""A tool call of the shared server runs one state of the code: the loaded one, or the server restarts into the new one."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable
from contextlib import suppress

import mcp.types as mt
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult

from hooks import config
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.mcp import _current
from scripts import mcp_daemon

RESTARTING = (
    "This call did not run: the code of the agentihooks server changed on disk, so the server restarts now. "
    "Call again in a moment."
)
IN_FLIGHT_SECONDS = 30.0
ANSWER_SECONDS = 1.0


def replace_process() -> None:
    """Run the same command again in this process, so its supervisor keeps the number it knows."""
    mcp_daemon.renew_start()
    os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], config.environ_without_files())


class OneCodeState(Middleware):
    """Refuses a tool call once a loaded module changed on disk, and replaces the process after the calls in flight."""

    def __init__(self, replace: Callable[[], None] = replace_process) -> None:
        self._replace = replace
        self._running = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._leaving: asyncio.Task[None] | None = None

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        if _current.changed_modules():
            if self._leaving is None or self._leaving.done():
                self._leaving = asyncio.create_task(self._leave())
            raise ToolError(RESTARTING)
        self._running += 1
        self._idle.clear()
        try:
            return await super().on_call_tool(context, call_next)
        finally:
            self._running -= 1
            if not self._running:
                self._idle.set()

    async def _leave(self) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._idle.wait(), IN_FLIGHT_SECONDS)
        await asyncio.sleep(ANSWER_SECONDS)
        try:
            self._replace()
        except OSError as error:
            log("MCP server restart failed, the next tool call tries again", {"error": str(error)})
