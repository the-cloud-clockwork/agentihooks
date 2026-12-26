"""One rule for what a caller may see, over list, read, call and prompt alike, and the marks of the guarded tools.

A component tagged ``role:<name>`` is shown to callers whose home was rendered for one of its roles, one tagged
``connector:<name>`` to callers whose home has every connector it names. The caller's home is a claim of the request:
it chooses what is shown and authorizes no write. A refused brain binding is no claim: it is read from the process.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, TypeVar, cast

from fastmcp.server.transforms import Transform, Visibility
from fastmcp.utilities.components import FastMCPComponent
from mcp.types import ToolAnnotations

from hooks.connectors import brain
from hooks.mcp import _peer, _session
from hooks.mcp._library import UNREADABLE, Home, caller_home
from scripts.swarm import brain_binding

if TYPE_CHECKING:
    from fastmcp.prompts import Prompt
    from fastmcp.resources import Resource, ResourceTemplate
    from fastmcp.server.transforms import GetPromptNext, GetResourceNext, GetResourceTemplateNext, GetToolNext
    from fastmcp.tools import Tool
    from fastmcp.utilities.versions import VersionSpec

ROLE = "role:"
CONNECTOR = "connector:"
GUARDED = frozenset({"condition_set", "condition_clear"})
ASK = {"anthropic/requiresUserInteraction": True}
HIDDEN = Visibility(False, match_all=True)
Shown = TypeVar("Shown", bound=FastMCPComponent)


async def _home() -> Home | None:
    try:
        return await caller_home()
    except UNREADABLE:
        return None


async def allowed(component: FastMCPComponent) -> bool:
    """Whether the current caller may see the component; one that names no home sees untagged components only."""
    roles = {tag.removeprefix(ROLE) for tag in component.tags if tag.startswith(ROLE)}
    connectors = {tag.removeprefix(CONNECTOR) for tag in component.tags if tag.startswith(CONNECTOR)}
    if not roles and not connectors:
        return True
    home = await _home()
    return home is not None and (not roles or home.role in roles) and connectors <= home.connectors


def _refused_a_brain() -> bool:
    """Whether the calling session was started with a refused brain binding; one started with none was not."""
    ours = _session.env_fallback_allowed()
    started = os.environ if ours else _peer.environment(_peer.caller_pid(), (brain_binding.VARIABLE,))
    binding = cast("Callable[[Mapping[str, str]], dict[str, str] | None]", brain_binding.current)(started)
    return binding is not None and binding["status"] != brain_binding.BOUND


async def names_connector(name: str) -> bool:
    """Whether the current caller's home names this connector, and for the brain, whether its session may have one."""
    home = await _home()
    if home is None or name not in home.connectors:
        return False
    return name != brain.NAME or not await asyncio.to_thread(_refused_a_brain)


async def _shown(components: Sequence[Shown]) -> list[Shown]:
    return [component for component in components if await allowed(component)]


class CallerVisibility(Transform):
    """Leaves a component the caller may not see out of each list and marks it hidden for each direct request."""

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return await _shown(tools)

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(name, call_next, version=version)
        if found is None or await allowed(found):
            return found
        return (await HIDDEN.list_tools([found]))[0]

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return await _shown(resources)

    async def get_resource(
        self, uri: str, call_next: GetResourceNext, *, version: VersionSpec | None = None
    ) -> Resource | None:
        found = await super().get_resource(uri, call_next, version=version)
        if found is None or await allowed(found):
            return found
        return (await HIDDEN.list_resources([found]))[0]

    async def list_resource_templates(self, templates: Sequence[ResourceTemplate]) -> Sequence[ResourceTemplate]:
        return await _shown(templates)

    async def get_resource_template(
        self, uri: str, call_next: GetResourceTemplateNext, *, version: VersionSpec | None = None
    ) -> ResourceTemplate | None:
        found = await super().get_resource_template(uri, call_next, version=version)
        if found is None or await allowed(found):
            return found
        return (await HIDDEN.list_resource_templates([found]))[0]

    async def list_prompts(self, prompts: Sequence[Prompt]) -> Sequence[Prompt]:
        return await _shown(prompts)

    async def get_prompt(
        self, name: str, call_next: GetPromptNext, *, version: VersionSpec | None = None
    ) -> Prompt | None:
        found = await super().get_prompt(name, call_next, version=version)
        if found is None or await allowed(found):
            return found
        return (await HIDDEN.list_prompts([found]))[0]


class GuardedTools(Transform):
    """Marks the tools only a master may use as destructive and, when asked for, as needing the user on every call."""

    def __init__(self, ask: bool) -> None:
        self._ask = ask

    def _marked(self, tool: Tool) -> Tool:
        if tool.name not in GUARDED:
            return tool
        meta = {**(tool.meta or {}), **(ASK if self._ask else {})}
        return tool.model_copy(update={"annotations": ToolAnnotations(destructive_hint=True), "meta": meta or None})

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [self._marked(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(name, call_next, version=version)
        return self._marked(found) if found is not None else None
