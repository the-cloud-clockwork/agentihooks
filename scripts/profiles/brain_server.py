"""Whether a rendered home gets the brain from the shared server, asked of that server, and its list without the direct one.

The answer is what naming the brain connector adds to the tools the shared server lists. Every failure to get it means
that the direct brain server stays.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors.brain import NAME
from hooks.mcp._library import THROWAWAY
from hooks.mcp._session import header
from scripts import tool_deps
from scripts.profiles import connectors, doctrine
from scripts.swarm import brain_binding
from scripts.targets._common import MCP_SERVER_NAME

if TYPE_CHECKING:
    from fastmcp import Client

KEY = "proxied_brain"
HOME = header(doctrine.HOMES[0])
HOME_HEADERS = frozenset(map(header, doctrine.HOMES))
CALLER_PREFIX = header("")
FILTERS = ("enabled_tools", "disabled_tools")
ANSWER_SECONDS = 10
TRIES = 2
CHILD_SECONDS = 30
ROOT = Path(__file__).resolve().parents[2]
_ANSWERS: ContextVar[dict[tuple[str, tuple[tuple[str, str], ...], str], list[str]] | None] = ContextVar(
    "install_answers", default=None
)


def _names_its_home(shared: Mapping[str, Any]) -> bool:
    """Whether a session behind this entry tells the shared server its home and sees every tool listed for it."""
    return (
        shared.get("type") == "http"
        and not HOME_HEADERS.isdisjoint(shared.get("headers") or {})
        and not any(shared.get(key) for key in FILTERS)
    )


def _client(url: str, headers: dict[str, str]) -> Client[Any]:
    from fastmcp.client.transports import StreamableHttpTransport

    from scripts import mcp_client

    return mcp_client.connect(StreamableHttpTransport(url, headers=headers))


async def _reached(client: Client[Any]) -> str:
    """The address the brain connector of the shared server says it forwards to."""
    from scripts import mcp_client

    said = json.loads(mcp_client.texts(await client.call_tool_mcp("connector_status", {"name": NAME}))[0])
    return str(said["connectors"][NAME]["status"]["mcp"])


async def _ask(url: str, headers: dict[str, str], home: Path, bound: str) -> list[str]:
    async with asyncio.timeout(ANSWER_SECONDS):
        async with _client(url, headers) as client:
            own = {tool.name for tool in await client.list_tools()}
        async with _client(url, {**headers, HOME: str(home)}) as client:
            added = {tool.name for tool in await client.list_tools()} - own
            found = sorted(name for name in added if name.startswith(f"{NAME}_"))
            if found and bound and brain_binding.origin(await _reached(client)) != brain_binding.origin(bound):
                return []
            return found


def _answer(url: str, headers: dict[str, str], home: Path, bound: str) -> list[str]:
    """The answer, asked from the Python of the installed command where that is another one.

    The Python that renders may hold an MCP client too old for the shared server. The headers can hold a key, so they
    reach the other process over its standard input.
    """
    if not tool_deps.servers_run_elsewhere():
        return asyncio.run(_ask(url, headers, home, bound))
    child = subprocess.run(
        [str(tool_deps.command_python()), "-m", __name__],
        input=json.dumps([url, headers, str(home), bound]),
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=CHILD_SECONDS,
        check=True,
    )
    return json.loads(child.stdout.splitlines()[-1])


@contextmanager
def install_answers() -> Generator[None, None, None]:
    """One install: each answer is asked once and shared by its homes; a later install asks again."""
    if _ANSWERS.get() is not None:
        yield
        return
    token = _ANSWERS.set({})
    try:
        yield
    finally:
        _ANSWERS.reset(token)


def proxied(servers: Mapping[str, dict[str, Any]], environ: Mapping[str, str], state: Path) -> list[str]:
    """The brain tools the shared server lists for a home that names the brain, none where the direct server stays.

    A swarm launch bound to a brain gives up its own entry only for a proxy that reaches the same origin. A question
    without an answer is asked once more: the shared server can be busy for about as long as one question may take.
    Inside ``install_answers`` an answer serves every home that asks the same server with the same headers and brain.
    """
    shared = servers.get(MCP_SERVER_NAME)
    if shared is None or brain_binding.SERVER not in servers or not _names_its_home(shared):
        return []
    sent = {name: value for name, value in shared["headers"].items() if not name.startswith(CALLER_PREFIX)}
    headers, unset = connectors._resolved(sent)  # pyright: ignore[reportPrivateUsage]
    if unset:
        return []
    binding = cast("Callable[[Mapping[str, str]], dict[str, str] | None]", brain_binding.current)(environ) or {}
    bound = binding.get("mcp", "")
    answers = _ANSWERS.get()
    asked = (str(shared["url"]), tuple(sorted(headers.items())), bound)
    if answers is not None and asked in answers:
        return answers[asked]
    state.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="brain-asked-", dir=state) as folder:
        index = Path(folder) / doctrine.DIR / doctrine.INDEX
        index.parent.mkdir()
        index.write_text(json.dumps({"docs": [], "connectors": {NAME: {}}, THROWAWAY: True}))
        for _ in range(TRIES):
            try:
                found = _answer(shared["url"], headers, Path(folder), bound)
            except Exception as exc:
                log("shared server not asked for the brain", {"fault": type(exc).__name__})
                continue
            if answers is not None:
                answers[asked] = found
            return found
    return []


def _policy(direct: Mapping[str, Any], tools: Sequence[str]) -> dict[str, Any]:
    """The approval and the tool filter of the direct brain, said of the same tools on the shared server."""
    approval, allowed = direct.get("default_tools_approval_mode"), direct.get("enabled_tools")
    barred = direct.get("disabled_tools") or ()
    own = {tool: tool.removeprefix(f"{NAME}_") for tool in tools}
    denied = [tool for tool, name in own.items() if name in barred or (allowed is not None and name not in allowed)]
    return {
        **({"tool_approvals": dict.fromkeys(tools, approval)} if approval else {}),
        **({"disabled_tools": denied} if denied else {}),
    }


def without_direct(servers: dict[str, dict[str, Any]], tools: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The servers without the direct brain where the shared one serves these tools of it."""
    shared = servers.get(MCP_SERVER_NAME)
    if not tools or shared is None or not _names_its_home(shared):
        return servers
    kept = {name: spec for name, spec in servers.items() if name != brain_binding.SERVER}
    return {**kept, MCP_SERVER_NAME: {**shared, **_policy(servers.get(brain_binding.SERVER, {}), tools)}}


def main() -> None:
    url, headers, home, bound = json.load(sys.stdin)
    print(json.dumps(asyncio.run(_ask(url, headers, Path(home), bound))))


if __name__ == "__main__":
    main()
