from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable
from weakref import WeakKeyDictionary

import mcp.types as mt
import watchfiles
from fastmcp import FastMCP
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from starlette.requests import Request
from starlette.responses import JSONResponse
from watchfiles import Change, DefaultFilter

from hooks.context import profile_chain
from hooks.mcp._library import LIBRARY, named_homes
from scripts.profiles import sidecar
from scripts.scheduler.process_timer import async_wait as scheduled_wait

logger = logging.getLogger(__name__)
STATES: WeakKeyDictionary[FastMCP[Any], Changes] = WeakKeyDictionary()
SESSIONS_KEPT = 1024
NOTIFICATIONS = (mt.ResourceListChangedNotification, mt.PromptListChangedNotification, mt.ToolListChangedNotification)


awatch = cast(Callable[..., AsyncGenerator[set[tuple[Change, str]], None]], getattr(watchfiles, "awatch"))


class ChainState(Protocol):
    read_state: Callable[[], dict[str, Any]]
    bundle_path: Callable[[dict[str, Any]], Path | None]
    user_bundle_path: Callable[[dict[str, Any]], Path | None]
    shared_bundle_path: Callable[[dict[str, Any]], Path | None]
    active_profile: Callable[[dict[str, Any]], str | None]
    linked_profiles: Callable[[dict[str, Any]], dict[str, Path]]


class Changes(Middleware):
    def __init__(self) -> None:
        self.dirty: dict[Path, int] = {}
        self.seen: OrderedDict[str, dict[Path, int]] = OrderedDict()
        self.watching = asyncio.Event()
        self.watcher: asyncio.Task[None] | None = None
        self.users = 0

    def mark(self, homes: frozenset[Path]) -> None:
        for home in homes:
            self.dirty[home] = self.dirty.get(home, 0) + 1

    async def on_request(
        self,
        context: MiddlewareContext[mt.Request[Any, Any]],
        call_next: CallNext[mt.Request[Any, Any], Any],
    ) -> Any:
        ctx = context.fastmcp_context
        if ctx is not None and ctx.request_context is not None and ctx.session.protocol_version < "2026-07-28":
            session = ctx.session_id
            seen = self.seen.setdefault(session, {})
            pending = {home: self.dirty.get(home, 0) for home in named_homes()}
            if any(generation > seen.get(home, 0) for home, generation in pending.items()):
                for notification in NOTIFICATIONS:
                    await ctx.send_notification(notification())
                seen.update(pending)
            self.seen.move_to_end(session)
            while len(self.seen) > SESSIONS_KEPT:
                self.seen.popitem(last=False)
        return await call_next(context)


def changes(mcp: FastMCP[Any]) -> Changes:
    if mcp not in STATES:
        STATES[mcp] = Changes()
    return STATES[mcp]


@runtime_checkable
class Invalidatable(Protocol):
    def invalidate(self) -> None: ...


def invalidate(mcp: FastMCP[Any]) -> None:
    for provider in mcp.providers:
        if isinstance(provider, Invalidatable):
            provider.invalidate()


def source_layers(home: Path | None = None) -> tuple[Path, ...]:
    source = cast(ChainState, profile_chain)
    state = source.read_state()
    bundle = source.bundle_path(state)
    user, shared = source.user_bundle_path(state), source.shared_bundle_path(state)
    chain = profile_chain.rendered_chain(home) if home is not None else []
    names = ",".join(chain) if chain else source.active_profile(state) or "default"
    dirs = profile_chain.rendered_dirs(bundle, names, source.linked_profiles(state), user, shared)
    roots = [path for _, path in profile_chain.package_layer(dirs, ("package", sidecar.PACKAGE))]
    roots += [path for _, path in profile_chain.bundle_roots(state, layer=True)]
    roots += [path for _, path in dirs]
    return tuple(dict.fromkeys(path.resolve() for path in roots if path.is_dir()))


def _inputs(change: Change, file: str) -> bool:
    if not DefaultFilter()(change, file):
        return False
    parts = Path(file).parts
    return (
        parts[-1] == "doctrine.yaml"
        or "manifestos" in parts
        or "templates" in parts
        or any(parts[position : position + 2] == (".claude", "skills") for position in range(len(parts) - 1))
    )


def _memberships() -> dict[Path, tuple[Path, ...]]:
    return {home: source_layers(home) for home in LIBRARY.roots()}


def _watch_paths(members: dict[Path, tuple[Path, ...]]) -> tuple[Path, ...]:
    layers = (*source_layers(), *(root for roots in members.values() for root in roots))
    names = ("doctrine.yaml", "manifestos", "templates", ".claude/skills")
    return tuple(dict.fromkeys(layer / name for layer in layers for name in names if (layer / name).exists()))


async def _watch_sources(mcp: FastMCP[Any]) -> None:
    from scripts.mcp_serving.watch import tell_changed

    state = changes(mcp)
    while True:
        try:
            members = _memberships()
            roots = _watch_paths(members)
            if not roots:
                await scheduled_wait(0.2)
                continue
            async for batch in awatch(
                *roots, watch_filter=_inputs, debounce=100, rust_timeout=200, yield_on_timeout=True
            ):
                state.watching.set()
                if batch:
                    affected = frozenset(
                        home
                        for home, layers in members.items()
                        if any(Path(file).is_relative_to(layer) for _, file in batch for layer in layers)
                    )
                    invalidate(mcp)
                    await tell_changed(mcp, affected)
                if _memberships() != members or _watch_paths(members) != roots:
                    break
        except Exception:
            logger.exception("the reload of the source layers failed")
            await scheduled_wait(1)


@asynccontextmanager
async def source_lifespan(mcp: FastMCP[Any]) -> AsyncGenerator[None]:
    state = changes(mcp)
    state.users += 1
    if state.watcher is None:
        state.watching.clear()
        state.watcher = asyncio.create_task(_watch_sources(mcp))
    try:
        yield
    finally:
        state.users -= 1
        if state.users == 0:
            state.watcher.cancel()
            with suppress(asyncio.CancelledError):
                await state.watcher
            state.watcher = None


async def reload(mcp: FastMCP[Any]) -> bool:
    from scripts.mcp_serving.watch import refresh, tell_changed

    invalidate(mcp)
    changed = await refresh(mcp)
    if not changed:
        await tell_changed(mcp, LIBRARY.roots())
    return changed


def register(mcp: FastMCP[Any]) -> None:
    mcp.add_middleware(changes(mcp))

    async def reload_route(_request: Request) -> JSONResponse:
        return JSONResponse({"changed": await reload(mcp)})

    mcp.custom_route("/reload", methods=["POST"])(reload_route)
