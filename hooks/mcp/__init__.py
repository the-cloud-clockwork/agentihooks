"""The agentihooks MCP server: one process per machine that serves every session over HTTP.

    python -m hooks.mcp
    MCP_CATEGORIES=channels,enforcement python -m hooks.mcp

`build_server` composes the categories and `serve` runs them; `agentihooks mcp` supervises the process.
"""

from __future__ import annotations

import asyncio
import ctypes
import gc
import importlib
import os
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Literal

from hooks.common import log
from hooks.mcp import _current
from hooks.mcp._session import CALLER_VARIABLES, LEDGER_TOKEN, SESSION_VARIABLES, set_env_fallback_allowed
from hooks.mcp.tools import ALL_CATEGORIES, CATEGORY_MODULES

if TYPE_CHECKING:
    from fastmcp import FastMCP

DEFAULT_TRANSPORT: Literal["http"] = "http"
_DEFAULT_HOST = "localhost"
_DEFAULT_PORT = 8642
ASK_VARIABLE = "AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION"
_M_ARENA_MAX = -8


def _stateless() -> bool:
    """No tool keeps a session, so a restart of the server costs a client nothing unless it asks for sessions."""
    return os.getenv("MCP_STATELESS_HTTP", "").strip().lower() not in ("0", "false", "no", "off")


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        print(
            f"[agentihooks] WARNING: {key}={raw!r} is not an integer; using {default}.",
            file=sys.stderr,
        )
        return default


def _env_choice(key: str) -> bool | None:
    """What a yes or no setting says, None when it says neither."""
    raw = os.getenv(key, "").strip().lower()
    return True if raw in ("1", "true", "yes", "on") else False if raw in ("0", "false", "no", "off") else None


def resolve_transport() -> Literal["http"]:
    from scripts.mcp_daemon import served_transport

    raw = os.getenv("MCP_TRANSPORT", "").strip().lower()
    if served_transport(raw) != DEFAULT_TRANSPORT:
        raise SystemExit(f"MCP_TRANSPORT={raw!r} is refused; use MCP_TRANSPORT=http.")
    return DEFAULT_TRANSPORT


def build_server(categories: Sequence[str] | None = None, name: str = "agentihooks") -> FastMCP[Any]:
    """An MCP server with the named categories, by default those of MCP_CATEGORIES, and the tools ALLOWED_TOOLS keeps.

    Every tool answers one JSON text and is registered with no output schema: older Claude Code refuses one.
    """
    from fastmcp import FastMCP
    from fastmcp.server.transforms import PromptsAsTools, ResourcesAsTools

    from hooks.mcp.middleware.observability import middleware
    from hooks.mcp.providers import templates
    from scripts.mcp_serving import bridge, limits, visibility, watch
    from scripts.updater import installed_version

    requested = _resolve_categories() if categories is None else categories
    mcp: FastMCP[Any] = FastMCP(
        name,
        version=installed_version(),
        instructions=watch.package_instructions() if "doctrine" in requested else None,
        lifespan=watch.content_lifespan,
        middleware=[*limits.limits(), *middleware(), watch.CallerInstructions()],
        list_page_size=limits.PAGE,
        on_duplicate="error",
        mask_error_details=True,
    )
    from starlette.requests import Request
    from starlette.responses import PlainTextResponse

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    from scripts.mcp_serving import lifespan as _lifespan

    watch.tell_by_home(mcp)
    _lifespan.register(mcp)
    unknown = [category for category in requested if category not in CATEGORY_MODULES]
    for category in requested:
        if category in unknown:
            log("MCP build_server unknown category", {"category": category})
            continue
        importlib.import_module(CATEGORY_MODULES[category]).register(mcp)
    templates.register(mcp, requested)
    mcp.add_transform(ResourcesAsTools(mcp))
    mcp.add_transform(PromptsAsTools(mcp))
    mcp.add_transform(bridge.BoundedBridge())
    _apply_allowed_tools_filter(mcp)
    mcp.add_transform(visibility.GuardedTools(_env_choice(ASK_VARIABLE)))
    mcp.add_transform(visibility.CallerVisibility())
    if unknown:
        print(
            f"[agentihooks] WARNING: ignoring unknown MCP categories {unknown}; "
            f"valid categories: {sorted(CATEGORY_MODULES)}",
            file=sys.stderr,
        )
    return mcp


def tool_names(mcp: FastMCP[Any]) -> list[str]:
    """The names of the tools the server serves, each once however many versions it has, outside an event loop."""
    return list(dict.fromkeys(tool.name for tool in asyncio.run(mcp.list_tools())))


def http_binding() -> dict[str, Any]:
    return {
        "host": os.getenv("MCP_HOST", _DEFAULT_HOST),
        "port": _env_int("MCP_PORT", _DEFAULT_PORT),
        "path": os.getenv("MCP_STREAMABLE_HTTP_PATH", "/mcp"),
        "stateless_http": _stateless(),
    }


def _ready(transport: str) -> FastMCP[Any]:
    """The server with every tool registered and the state question answered."""
    from scripts.mcp_serving.restart import OneCodeState

    mcp = build_server()
    if not tool_names(mcp):
        print(
            "[agentihooks] WARNING: MCP server started with ZERO tools "
            f"(requested categories: {_resolve_categories()}). Check MCP_CATEGORIES.",
            file=sys.stderr,
        )
    _current.serve_state(mcp, transport)
    mcp.add_middleware(OneCodeState())
    return mcp


def _share_arenas() -> None:
    """Let all threads allocate from two arenas: glibc gives each thread its own, which keeps what a call freed."""
    if sys.platform == "linux" and (mallopt := getattr(ctypes.CDLL(None), "mallopt", None)):
        mallopt(_M_ARENA_MAX, 2)


def serve() -> None:
    """Serve every session of this machine until the process is stopped.

    The identity of the shell that started the process names one session, so the process drops it. What the start loads
    lives as long as the process, so garbage collection waits until then and never walks it again.
    """
    from scripts import local_secret, owned_launches

    owned_launches.claim_environment(stateless_http=_stateless())
    _share_arenas()
    _current.remember()
    set_env_fallback_allowed(False)
    for name in (*CALLER_VARIABLES, *SESSION_VARIABLES, LEDGER_TOKEN):
        os.environ.pop(name, None)
    transport = resolve_transport()
    gc.disable()
    try:
        mcp = _ready(transport)
        gc.freeze()
    finally:
        gc.enable()
    guards = local_secret.guards(local_secret.configured())
    network = http_binding()
    guarded = {"middleware": guards, "sockets": local_secret.sockets(network["host"], network["port"])}
    mcp.run(transport=transport, show_banner=False, **network, **(guarded if guards else {}))


def _resolve_categories() -> list[str]:
    """Read MCP_CATEGORIES env var and return a list of category names."""
    raw = os.getenv("MCP_CATEGORIES", "").strip()
    if not raw or raw.lower() == "all":
        return list(ALL_CATEGORIES)
    return [c.strip().lower() for c in raw.split(",") if c.strip()]


def _apply_allowed_tools_filter(mcp: FastMCP[Any]) -> None:
    allowed = {name.strip().lower() for name in os.getenv("ALLOWED_TOOLS", "").split(",") if name.strip()}
    if allowed:
        mcp.enable(names=allowed, only=True)
        mcp.enable(components={"resource", "template", "prompt"})
