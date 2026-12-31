"""The content watcher of the serving process, and the server instructions each caller's home carries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

import mcp.types as mt
from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from mcp.server.context import ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ServerEvent

from hooks.mcp._library import LIBRARY, UNREADABLE, caller_home, named_homes
from scripts.profiles import sidecar
from scripts.scheduler.process_timer import async_wait as scheduled_wait

logger = logging.getLogger(__name__)
SECONDS = 15.0
INSTRUCTIONS_LIMIT = 2_000
CHANGED: ContextVar[frozenset[Path] | None] = ContextVar("the homes a list change is about", default=None)
Told = Callable[[frozenset[Path]], None]
LISTENER: ContextVar[Told | None] = ContextVar("notes that the listening client was told of homes", default=None)
Greeting = TypeVar("Greeting", mt.InitializeResult, mt.DiscoverResult)


class HomeBus(InMemorySubscriptionBus):
    """Hands the news of a changed home on to the sessions that name it, and any other news to every listener."""

    def subscribe(self, listener: Callable[[ServerEvent], None]) -> Callable[[], None]:
        homes, note = named_homes(), LISTENER.get()

        def told(event: ServerEvent) -> None:
            changed = CHANGED.get()
            if changed is None or homes & changed:
                listener(event)
                if note and changed:
                    note(homes & changed)

        return super().subscribe(told)


class HomeListen(ListenHandler):
    """Knows which client listens for all three kinds, so that its next request does not tell it the same again."""

    def __init__(self, bus: InMemorySubscriptionBus, heard: Callable[[str, frozenset[Path]], None]) -> None:
        super().__init__(bus)
        self._heard = heard

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], params: mt.SubscriptionsListenRequestParams
    ) -> mt.SubscriptionsListenResult:
        from scripts.mcp_serving.lifespan import calling_client

        asked = params.notifications
        if asked.tools_list_changed and asked.prompts_list_changed and asked.resources_list_changed:
            LISTENER.set(partial(self._heard, await calling_client()))
        return await super().__call__(ctx, params)


def tell_by_home(mcp: FastMCP[Any]) -> None:
    """Serve the listening sessions of this server from a bus that knows their homes."""
    from scripts.mcp_serving.lifespan import changes
    from scripts.mcp_serving.limits import HttpListCache

    server = mcp._mcp_server  # pyright: ignore[reportPrivateUsage]
    server.middleware.append(HttpListCache(cache_ttl=30))
    if server.subscriptions is not None:
        server.subscriptions = bus = HomeBus()
        server.add_request_handler(
            "subscriptions/listen", mt.SubscriptionsListenRequestParams, HomeListen(bus, changes(mcp).heard)
        )


async def refresh(mcp: FastMCP[Any]) -> bool:
    changed = await asyncio.to_thread(LIBRARY.refresh)
    if changed:
        await tell_changed(mcp, changed)
    return bool(changed)


async def tell_changed(mcp: FastMCP[Any], changed: frozenset[Path]) -> None:
    from scripts.mcp_serving.lifespan import changes

    changes(mcp).mark(changed)
    news = CHANGED.set(changed)
    try:
        await mcp.notify_resources_changed()
        await mcp.notify_prompts_changed()
        await mcp.notify_tools_changed()
    finally:
        CHANGED.reset(news)


async def _watch(mcp: FastMCP[Any]) -> None:
    from scripts.mcp_serving.abandoned import DetachedState

    detached = DetachedState()
    while True:
        try:
            await scheduled_wait(SECONDS)
        except Exception:
            logger.exception("the wait of the content watcher failed")
            await asyncio.sleep(SECONDS)
        detached.retire()
        try:
            await refresh(mcp)
        except Exception:
            logger.exception("the reload of the changed content failed")


@asynccontextmanager
async def content_lifespan(mcp: FastMCP[Any]) -> AsyncGenerator[dict[str, Any]]:
    from scripts.mcp_serving.lifespan import source_lifespan

    async with source_lifespan(mcp):
        watcher = asyncio.create_task(_watch(mcp))
        try:
            yield {}
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher


def package_instructions() -> str:
    """What the server says to a caller that names no home."""
    found = sidecar.load(sidecar.PACKAGE, sidecar.registered([sidecar.PACKAGE]))
    return found.instructions[:INSTRUCTIONS_LIMIT] if found else ""


async def _instructed(result: Greeting) -> Greeting:
    try:
        home = await caller_home()
    except UNREADABLE:
        return result
    if home is None or not home.instructions:
        return result
    return result.model_copy(update={"instructions": home.instructions[:INSTRUCTIONS_LIMIT]})


class CallerInstructions(Middleware):
    """Greets each caller with the instructions its own home was rendered with, on either protocol revision."""

    async def on_initialize(
        self,
        context: MiddlewareContext[mt.InitializeRequest],
        call_next: CallNext[mt.InitializeRequest, mt.InitializeResult | None],
    ) -> mt.InitializeResult | None:
        result = await super().on_initialize(context, call_next)
        return None if result is None else await _instructed(result)

    async def on_discover(
        self,
        context: MiddlewareContext[mt.DiscoverRequest],
        call_next: CallNext[mt.DiscoverRequest, mt.DiscoverResult | dict[str, Any]],
    ) -> mt.DiscoverResult | dict[str, Any]:
        result = await super().on_discover(context, call_next)
        return await _instructed(result) if isinstance(result, mt.DiscoverResult) else result
