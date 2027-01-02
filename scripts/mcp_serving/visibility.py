"""One rule for what a caller may see, over list, read, call and prompt alike, and the marks of the guarded tools.

A component tagged for an audience, a connector or a swarm is shown to the callers that hold the tag: one of the
audiences it names, every connector it names. What a caller holds comes from its request: it chooses what is shown and
authorizes no write.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from fastmcp.server.transforms import Transform, Visibility
from fastmcp.utilities.components import FastMCPComponent
from mcp.types import ToolAnnotations

from hooks.connectors import brain
from hooks.context import profile_chain
from hooks.mcp import _session
from hooks.mcp._library import UNREADABLE, Home, caller_home
from hooks.mcp._tags import (
    AUDIENCES,
    CONNECTOR,
    DEPRECATED,
    KEEP_SHORT,
    REPLACED_BY,
    ROLE,
    SWARM,
    replaced_by,
    session_tags,
)
from scripts.swarm import brain_binding

if TYPE_CHECKING:
    from fastmcp.prompts import Prompt
    from fastmcp.resources import Resource, ResourceTemplate
    from fastmcp.server.transforms import GetPromptNext, GetResourceNext, GetResourceTemplateNext, GetToolNext
    from fastmcp.tools import Tool
    from fastmcp.utilities.versions import VersionSpec

ASKING = frozenset({"enforcement_clear"})
GUARDED = ASKING | {"condition_set", "condition_clear"}
AGENT_VARIABLES = ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM", _session.WORKER_RUN)
ASK = {"anthropic/requiresUserInteraction": True}
HIDDEN = Visibility(False, match_all=True)
Shown = TypeVar("Shown", bound=FastMCPComponent)


async def _home() -> Home | None:
    try:
        return await caller_home()
    except UNREADABLE:
        return None


def _holds(component: FastMCPComponent, held: frozenset[str]) -> bool:
    audience = {tag for tag in component.tags if tag in AUDIENCES or tag.startswith(ROLE)}
    needed = {tag for tag in component.tags if tag == SWARM or tag.startswith(CONNECTOR)}
    return (not audience or not audience.isdisjoint(held)) and needed <= held


async def allowed(component: FastMCPComponent) -> bool:
    """Whether the current caller may see the component; one that holds no tag sees those that ask for none."""
    from fastmcp.tools import Tool

    tags = await session_tags()
    if (
        isinstance(component, Tool)
        and "role:documentation" in tags
        and component.name not in {"list_resources", "read_resource", "list_prompts", "get_prompt"}
    ):
        return False
    return _holds(component, frozenset()) or _holds(component, tags)


def another_brain(name: str, home: Path | None, *kinds: str) -> bool:
    """Whether this connector is a brain and none of these addresses of the server is that of the session's own brain.

    The binding is that of the calling process, else that of the launch its home was rendered for; a session refused a
    brain has none of its own.
    """
    if name not in brain.NAMES:
        return False
    current = cast("Callable[[Mapping[str, str]], dict[str, str] | None]", brain_binding.current)
    rendered = profile_chain.rendered_brain(home) if home is not None else {}
    binding = current(_session.launched_with(brain_binding.VARIABLE)) or rendered
    return bool(binding) and not any(brain_binding.reached(binding, kind, os.environ) for kind in kinds)


async def names_connector(name: str) -> bool:
    """Whether the current caller's home names this connector, and for the brain, whether it is its session's."""
    home = await _home()
    if home is None or name not in home.connectors:
        return False
    return not await asyncio.to_thread(another_brain, name, home.root, "mcp")


async def _shown(components: Sequence[Shown]) -> list[Shown]:
    held = frozenset[str]()
    if not all(_holds(component, held) for component in components):
        held = await session_tags()
    return [component for component in components if _holds(component, held)]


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


class Tagged(Transform):
    """Tags whatever a provider offers."""

    def __init__(self, tag: str) -> None:
        self._tag = tag

    def _tagged(self, component: Shown) -> Shown:
        return component.model_copy(update={"tags": {*component.tags, self._tag}})

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [self._tagged(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(name, call_next, version=version)
        return self._tagged(found) if found is not None else None

    async def list_resources(self, resources: Sequence[Resource]) -> Sequence[Resource]:
        return [self._tagged(resource) for resource in resources]

    async def get_resource(
        self, uri: str, call_next: GetResourceNext, *, version: VersionSpec | None = None
    ) -> Resource | None:
        found = await super().get_resource(uri, call_next, version=version)
        return self._tagged(found) if found is not None else None

    async def list_resource_templates(self, templates: Sequence[ResourceTemplate]) -> Sequence[ResourceTemplate]:
        return [self._tagged(template) for template in templates]

    async def get_resource_template(
        self, uri: str, call_next: GetResourceTemplateNext, *, version: VersionSpec | None = None
    ) -> ResourceTemplate | None:
        found = await super().get_resource_template(uri, call_next, version=version)
        return self._tagged(found) if found is not None else None

    async def list_prompts(self, prompts: Sequence[Prompt]) -> Sequence[Prompt]:
        return [self._tagged(prompt) for prompt in prompts]

    async def get_prompt(
        self, name: str, call_next: GetPromptNext, *, version: VersionSpec | None = None
    ) -> Prompt | None:
        found = await super().get_prompt(name, call_next, version=version)
        return self._tagged(found) if found is not None else None


class OldName(Transform):
    """Serves a tool under its deprecated name too, with the visibility and the marks of the tool itself."""

    def __init__(self, old: str, new: str) -> None:
        self._old, self._new = old, new

    def _renamed(self, tool: Tool) -> Tool:
        return tool.model_copy(
            update={
                "name": self._old,
                "description": f"Deprecated: use {self._new}. {tool.description or ''}".strip(),
                "tags": {*tool.tags, DEPRECATED},
                "meta": {**(tool.meta or {}), **replaced_by(self._new)},
            }
        )

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [*tools, *(self._renamed(tool) for tool in tools if tool.name == self._new)]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(self._new if name == self._old else name, call_next, version=version)
        return self._renamed(found) if found is not None and name == self._old else found


class GuardedTools(Transform):
    """The interaction mark advertises a possible question; a filtered clear skips the question inside its call.

    An agent must never stop at a question on screen, so unless the setting decides it for everyone the mark
    stands only for a Claude Code session that is no named agent, no swarm session and no worker run.
    """

    def __init__(self, ask: bool | None) -> None:
        self._ask = ask

    def _asks(self) -> bool:
        if self._ask is not None:
            return self._ask
        person = _session.caller_value(_session.TARGET) == "claude"
        return person and not any(map(_session.caller_value, AGENT_VARIABLES))

    def _marked(self, tool: Tool) -> Tool:
        names = {tool.name, (tool.meta or {}).get(REPLACED_BY)}
        if tool.name == "read_resource":
            tool = tool.model_copy(update={"meta": {**(tool.meta or {}), **KEEP_SHORT}})
        if GUARDED.isdisjoint(names):
            return tool
        asks = not ASKING.isdisjoint(names) and self._asks()
        meta = {**(tool.meta or {}), **(ASK if asks else {})}
        return tool.model_copy(update={"annotations": ToolAnnotations(destructive_hint=True), "meta": meta or None})

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [self._marked(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: GetToolNext, *, version: VersionSpec | None = None) -> Tool | None:
        found = await super().get_tool(name, call_next, version=version)
        return self._marked(found) if found is not None else None
