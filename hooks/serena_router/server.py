from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)
from starlette.requests import Request

from hooks.serena_router.binding import (
    PRIMARY,
    ROOT_ARG,
    Binding,
    BindingError,
    ensure_excluded,
    inherit_project_config,
    resolve,
)
from hooks.serena_router.pool import BackendError, Pool

ACTIVATE = "activate_project"
SESSION_HEADER = "mcp-session-id"
# Listed only when the endpoint's `tools` query names them.
OPT_IN = frozenset({"read_file", "search_for_pattern"})

UNBOUND = (
    "No project is active for this session. The router may have restarted. "
    "Call activate_project with the absolute path of your worktree, then retry."
)


def _text(message: str, *, error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=error)


def edit_tools(tools: list[Tool]) -> frozenset[str]:
    return frozenset(t.name for t in tools if not (t.annotations and t.annotations.read_only_hint))


def listed(tools: list[Tool], values: list[str]) -> list[Tool]:
    named = {name for value in values for name in value.split(",")}
    return [t for t in tools if t.name not in OPT_IN - named]


async def activate(pool: Pool, binding: Binding, project: str) -> CallToolResult:
    try:
        root, kind = resolve(project)
        inherit_project_config(root)
        ensure_excluded(root)
        await pool.get(root)
    except (BindingError, BackendError) as exc:
        return _text(str(exc), error=True)
    binding.root, binding.kind = root, kind
    if kind == PRIMARY:
        return _text(f"Active project: {root} (primary checkout: reads only, edits are refused).")
    return _text(f"Active project: {root} (worktree).")


async def carried_binding(binding: Binding, arguments: dict[str, Any]) -> Binding:
    """The binding of the root a call carries, else the session's, so agents sharing one session keep their worktrees."""
    root = arguments.get(ROOT_ARG)
    if root is None:
        return binding
    return Binding(*await asyncio.to_thread(resolve, str(root)))


async def dispatch(
    pool: Pool, binding: Binding, edits: frozenset[str], name: str, arguments: dict[str, Any]
) -> CallToolResult:
    if name == ACTIVATE:
        return await activate(pool, binding, str(arguments.get("project", "")))
    try:
        binding = await carried_binding(binding, arguments)
    except BindingError as exc:
        return _text(f"{exc}. {UNBOUND}", error=True)
    arguments = {key: value for key, value in arguments.items() if key != ROOT_ARG}
    if binding.root is None:
        return _text(UNBOUND, error=True)
    if not binding.root.is_dir():
        released, binding.root, binding.kind = binding.root, None, ""
        return _text(f"{released} no longer exists. {UNBOUND}", error=True)
    if name in edits and binding.kind == PRIMARY:
        return _text(
            f"Refused: {name} edits files and this session is bound to the primary checkout {binding.root}. "
            "Activate the absolute path of your worktree first.",
            error=True,
        )
    try:
        backend = await pool.get(binding.root)
        result = await backend.call(name, arguments)
    except BackendError as exc:
        return _text(str(exc), error=True)
    if name in edits:
        result.content.append(TextContent(type="text", text=f"(applied in {binding.root})"))
    return result


def binding_for_call(pool: Pool, binding: Binding, name: str, meta: Mapping[str, Any]) -> Binding:
    session_id, thread_id = meta.get("sessionId"), meta.get("threadId")
    if not isinstance(session_id, str) or not session_id or not isinstance(thread_id, str) or not thread_id:
        return binding
    if session_id == thread_id:
        pool.parents[session_id] = binding
    elif binding.root is None and name != ACTIVATE:
        return pool.parents.get(session_id, binding)
    return binding


def build_server(pool: Pool, tools: list[Tool]) -> Server[Any]:
    edits = edit_tools(tools)
    # The router answers activation and refusals itself, without structured content a declared schema would demand.
    tools = [t.model_copy(update={"output_schema": None}) for t in tools]

    async def _list_tools(
        context: ServerRequestContext[Any, Request], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        request = context.request
        if request and (session := request.headers.get(SESSION_HEADER)):
            pool.binding(session)
        return ListToolsResult(tools=listed(tools, request.query_params.getlist("tools") if request else []))

    async def _call_tool(context: ServerRequestContext[Any, Request], params: CallToolRequestParams) -> CallToolResult:
        session = context.request.headers.get(SESSION_HEADER, "") if context.request else ""
        meta: Mapping[str, Any] = (context.params or {}).get("_meta") or {}
        binding = binding_for_call(pool, pool.binding(session), params.name, meta)
        return await dispatch(pool, binding, edits, params.name, params.arguments or {})

    return Server("serena", on_list_tools=_list_tools, on_call_tool=_call_tool)
