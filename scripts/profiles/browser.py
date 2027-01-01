from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from types import ModuleType

    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    from mcp import types
    from mcp.server.lowlevel import Server

from hooks.context.profile_chain import PACKAGE_PREFIX
from scripts import tool_deps
from scripts.targets._common import _install_module

ROLES = frozenset(("engineer", "cicd", "planner", "master", "qa", "documentation"))
NAME = "playwright-cmd"
EXTENSION = "playwright-ext-"
START = 'exec "$(dirname "$(readlink -f "$0")")/python" "$@"'
NAMED_BUILD = """
import importlib.util

if importlib.util.find_spec("playwright"):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        print(playwright.chromium.executable_path)
"""


def enabled(chain: list[str]) -> bool:
    return any(name.removeprefix(PACKAGE_PREFIX) in ROLES for name in chain)


def proxy_enabled(chain: list[str]) -> bool:
    return enabled(chain) and any(
        name.removeprefix(PACKAGE_PREFIX) in {"master", "qa", "documentation", "frontend"} for name in chain
    )


def server_python() -> str:
    """The Python the browser server runs on: the one of the installed command, or the one that renders without it."""
    install = cast("ModuleType", _install_module())
    return str(tool_deps.command_python() or install._detect_venv() or sys.executable)


def spec() -> dict[str, Any]:
    """The start of the browser server as a home holds it.

    Each install of the command puts it in a folder with a new name, so the home names only the link of the command and
    the server finds the folder at start. Its process then runs under the folder's own path, by which an install sees
    that the folder is in use.
    """
    module = ["-I", "-m", __name__]
    if tool_deps.command_python() is None or os.name != "posix":
        return {"command": server_python(), "args": module}
    link = Path.home() / ".local" / "bin" / "agentihooks"
    return {"command": "/bin/sh", "args": ["-c", START, str(link), *module]}


def _has_build(python: tuple[str, ...]) -> bool | None:
    try:
        build = tool_deps.call([*python, "-c", NAMED_BUILD])
    except (OSError, RuntimeError) as exc:
        print(f"deps browser: {exc}", file=sys.stderr)
        return False
    return Path(build).is_file() if build else None


def missing_builds() -> list[tuple[str, ...]]:
    """The Pythons whose playwright names a Chromium build that is not installed or cannot be read, of the one this
    server starts from, isolated as it starts, and the system one other tools use; one without playwright is passed
    over."""
    pythons = ((server_python(), "-I"), ("python3",))
    with ThreadPoolExecutor() as pool:
        builds = dict(zip(pythons, pool.map(_has_build, pythons), strict=True))
    if all(found is None for found in builds.values()):
        raise RuntimeError(f"neither {pythons[0][0]} nor python3 has the playwright package")
    return [python for python, found in builds.items() if found is False]


def install_missing_builds() -> None:
    """Install each missing build from the Python that names it. Playwright's clean up stays off: it deletes a build
    another Python still uses once that Python's playwright has moved."""
    for python in missing_builds():
        try:
            tool_deps.call(["env", "PLAYWRIGHT_SKIP_BROWSER_GC=1", *python, "-m", "playwright", "install", "chromium"])
        except RuntimeError as exc:
            print(f"deps browser: {exc}", file=sys.stderr)


def configure(servers: dict[str, Any], chain: list[str]) -> dict[str, Any]:
    if not enabled(chain):
        return servers
    return {
        **{
            name: server
            for name, server in servers.items()
            if "playwright" not in name.lower()
            or (name.startswith(EXTENSION) and "headed" not in chain)
            or ("headed" in chain and name == "playwright-headed")
        },
        **({NAME: spec()} if proxy_enabled(chain) else {}),
    }


def output_folder() -> Path:
    from scripts.swarm_ledger.ledger_workspace import folder

    swarm, task = os.environ.get("AGENTIHOOKS_SWARM"), os.environ.get("AGENTIHOOKS_SWARM_TASK")
    out = folder(swarm, task or "master") if swarm else Path.home() / ".agentihooks" / "browser"
    out.mkdir(parents=True, exist_ok=True)
    return out.resolve()


def parameters(out: Path, executable: str) -> StdioTransport:
    from fastmcp.client.transports import StdioTransport

    from scripts.profiles import ledger_trust

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("DISPLAY", "WAYLAND_DISPLAY") and not key.startswith("PLAYWRIGHT_MCP_")
    }
    return StdioTransport(
        command="playwright-mcp",
        args=[
            "--headless",
            "--isolated",
            "--executable-path",
            ledger_trust.launcher(executable),
            "--viewport-size",
            "1920x1080",
            "--output-dir",
            str(out),
        ],
        cwd=str(out),
        env=env,
        keep_alive=False,
    )


async def call(session: Upstream, out: Path, name: str, arguments: dict[str, Any]) -> types.CallToolResult:
    args = dict(arguments)
    if args.get("filename"):
        args["filename"] = str(out / Path(args["filename"]).name)
    return await session.call_tool(name, args)


def proxy(session: Upstream, out: Path) -> Server[Any]:
    from mcp.server.lowlevel import Server

    async def list_tools(context: object, params: object) -> types.ListToolsResult:
        return await session.list_tools()

    async def call_tool(context: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await call(session, out, params.name, params.arguments or {})

    return Server("swarm-browser", on_list_tools=list_tools, on_call_tool=call_tool)


def fingerprint() -> str | None:
    found = shutil.which("playwright-mcp")
    if not found:
        return None
    cli = Path(found).resolve()
    return f"{cli} {cli.stat().st_mtime_ns}"


def tools_file() -> Path:
    return Path.home() / ".agentihooks" / "browser" / "tools.json"


def cached_tools(key: str | None) -> list[types.Tool] | None:
    from mcp import types

    if key is None:
        return None
    try:
        saved = json.loads(tools_file().read_text())
        if saved["key"] != key:
            return None
        return [types.Tool.model_validate(tool) for tool in saved["tools"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_tools(tools: list[types.Tool], key: str | None) -> None:
    if key is None:
        return
    path = tools_file()
    path.parent.mkdir(exist_ok=True)
    dumped = [tool.model_dump(by_alias=True) for tool in tools]
    path.write_text(json.dumps({"key": key, "tools": dumped}))


class Upstream:
    def __init__(self, out: Path) -> None:
        import anyio

        self.out = out
        self.wanted = anyio.Event()
        self.ready = anyio.Event()

    async def run(self) -> None:
        await self.wanted.wait()
        import anyio.to_thread
        from playwright.async_api import async_playwright

        from scripts import mcp_client

        async with async_playwright() as playwright:
            transport = await anyio.to_thread.run_sync(parameters, self.out, playwright.chromium.executable_path)
        async with mcp_client.connect(transport, roots=[self.out.as_uri()]) as client:
            self.client = client
            self.ready.set()
            await anyio.sleep_forever()

    async def started(self) -> Client[Any]:
        self.wanted.set()
        await self.ready.wait()
        return self.client

    async def list_tools(self) -> types.ListToolsResult:
        from mcp import types

        key = fingerprint()
        tools = cached_tools(key)
        if tools is not None:
            return types.ListToolsResult(tools=tools)
        result = await (await self.started()).list_tools_mcp()
        save_tools(result.tools, key)
        return result

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        return await (await self.started()).call_tool_mcp(name, arguments)


async def serve() -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    out = output_folder()
    upstream = Upstream(out)
    server = proxy(upstream, out)
    async with anyio.create_task_group() as group:
        group.start_soon(upstream.run)
        async with stdio_server() as (incoming, outgoing):
            await server.run(incoming, outgoing, server.create_initialization_options())
        group.cancel_scope.cancel()


if __name__ == "__main__":
    asyncio.run(serve())
