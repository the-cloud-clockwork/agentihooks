"""The provider or proxy of each installed connector on the shared server, under the connector's own name, or under
none where the connector offers resources alone in a scheme of its own.

The server serves every session of the machine, so it mounts what is installed; a caller reaches only the connectors
its home names. For any other caller the connector is not even asked, so a proxy whose server is away delays nobody.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from fastmcp import FastMCP
from fastmcp.server.providers import FastMCPProvider, Provider

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors import contract, discovery
from hooks.connectors.attempt import attempt
from hooks.connectors.contract import Connector, ConnectorError
from hooks.mcp._tags import CONNECTOR
from scripts.mcp_serving.visibility import Tagged, names_connector

if TYPE_CHECKING:
    from fastmcp.prompts import Prompt
    from fastmcp.resources import Resource, ResourceTemplate
    from fastmcp.tools import Tool
    from fastmcp.utilities.versions import VersionSpec


LOAD_S = 30.0


class CallerConnector(Provider):
    """What one connector offers, for the callers whose home names it."""

    def __init__(self, name: str, offer: Provider | Callable[[], Provider]) -> None:
        super().__init__()
        self._name = name
        self._inner = offer if isinstance(offer, Provider) else Provider()
        self._later = None if isinstance(offer, Provider) else offer
        self._loading = asyncio.Lock()
        self._failed = False

    async def _open(self) -> bool:
        if self._failed or not await names_connector(self._name):
            return False
        await self._load()
        return not self._failed

    async def _load(self) -> None:
        """Make a provider that was left for its first caller; one that does not load stays away, by its name."""
        async with self._loading:
            if self._later is None:
                return
            made = await asyncio.to_thread(attempt, self._later, LOAD_S)
            self._later = None
            if made.answer is None:
                self._failed = True
                log("connector proxy did not load", {"connector": self._name, "fault": made.fault})
            else:
                self._inner = made.answer

    async def _list_tools(self) -> Sequence[Tool]:
        return await self._inner.list_tools() if await self._open() else []

    async def _get_tool(self, name: str, version: VersionSpec | None = None) -> Tool | None:
        if not await self._open():
            return await super()._get_tool(name, version)
        return await self._inner.get_tool(name, version)

    async def _list_resources(self) -> Sequence[Resource]:
        return await self._inner.list_resources() if await self._open() else []

    async def _get_resource(self, uri: str, version: VersionSpec | None = None) -> Resource | None:
        if not await self._open():
            return await super()._get_resource(uri, version)
        return await self._inner.get_resource(uri, version)

    async def _list_resource_templates(self) -> Sequence[ResourceTemplate]:
        if not await self._open():
            return await super()._list_resource_templates()
        return await self._inner.list_resource_templates()

    async def _get_resource_template(self, uri: str, version: VersionSpec | None = None) -> ResourceTemplate | None:
        if not await self._open():
            return await super()._get_resource_template(uri, version)
        return await self._inner.get_resource_template(uri, version)

    async def _list_prompts(self) -> Sequence[Prompt]:
        return await self._inner.list_prompts() if await self._open() else []

    async def _get_prompt(self, name: str, version: VersionSpec | None = None) -> Prompt | None:
        if not await self._open():
            return await super()._get_prompt(name, version)
        return await self._inner.get_prompt(name, version)

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None]:
        """The connector's own start and end; one that does not start stays away and the server goes on."""
        async with AsyncExitStack() as running:
            try:
                await running.enter_async_context(self._inner.lifespan())
            except Exception as exc:
                self._failed = True
                log("connector provider did not start", {"connector": self._name, "fault": type(exc).__name__})
            yield


def namespace(name: str) -> str:
    return name.replace("-", "_")


@dataclass(frozen=True)
class ProxySpec:
    target: Any
    mode: str = "auto"


def _proxy(target: Any) -> Provider:
    from fastmcp.server import create_proxy
    from fastmcp.server.providers.proxy import ProxyClient

    spec = target if isinstance(target, ProxySpec) else ProxySpec(target)
    client = ProxyClient[Any](spec.target, forward_incoming_headers=False, mode=spec.mode)
    return FastMCPProvider(create_proxy(client, mode=spec.mode))


def _offered(connector: Connector) -> Provider | Callable[[], Provider] | None:
    """The provider a connector brings, else what makes the proxy it asks for, else None."""
    for facet in contract.FACETS:
        offer: Callable[[], object] | None = getattr(connector, facet, None)
        if offer is None:
            continue
        outcome = attempt(offer)
        found = outcome.answer
        if outcome.fault:
            raise ConnectorError(f"its {facet} fails: {outcome.fault}")
        if facet == contract.PROXY:
            return partial(_proxy, found)
        if isinstance(found, FastMCP):
            return FastMCPProvider(cast("FastMCP[Any]", found))
        if isinstance(found, Provider):
            return found
        raise ConnectorError(f"its {facet} returns no provider")
    return None


def connector_providers(connectors: Mapping[str, Connector]) -> list[tuple[Provider, str]]:
    providers: list[tuple[Provider, str]] = []
    for name, connector in connectors.items():
        try:
            offered = _offered(connector)
        except (ConnectorError, TypeError, ValueError) as exc:
            log("connector not mounted", {"connector": name, "reason": str(exc)})
            continue
        if offered is not None:
            served = CallerConnector(name, offered)
            served.add_transform(Tagged(CONNECTOR + name))
            providers.append((served, "" if getattr(connector, "own_scheme", False) else namespace(name)))
    return providers


def mount(mcp: FastMCP[Any]) -> list[str]:
    mounted: list[str] = []
    for name in discovery.installed():
        try:
            connector = discovery.load(name)
        except ConnectorError as exc:
            log("connector not mounted", {"connector": name, "reason": str(exc)})
            continue
        for provider, prefix in connector_providers({name: connector}):
            mcp.add_provider(provider, namespace=prefix)
            mounted.append(name)
    return mounted
