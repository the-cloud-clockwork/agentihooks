import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import patch

from scripts import mcp_daemon, owned_exec, owned_launches, tool_deps

if TYPE_CHECKING:
    from fastmcp import FastMCP

Mode = Literal["legacy", "auto"]
Ask = Callable[[], Awaitable[tuple[set[str], list[str]]]]
ROOT = Path(__file__).resolve().parents[2]
HOST = "127.0.0.1"
SECONDS = 60
TOLD_SECONDS = 45
REQUESTS = 5
SETTLE = 0.2
CHANGED = {
    "notifications/resources/list_changed",
    "notifications/prompts/list_changed",
    "notifications/tools/list_changed",
}


def _free_port() -> int:
    with socket.socket() as found:
        found.bind((HOST, 0))
        return int(found.getsockname()[1])


@asynccontextmanager
async def _asking(url: str, home: str, mode: Mode) -> AsyncGenerator[Ask]:
    """A client of this process that asks many times at once and says what it listed and which notices it got."""
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from hooks.mcp._session import header

    heard: list[str] = []

    async def hear(message: Any) -> None:
        if (method := getattr(message, "method", "")) in CHANGED:
            heard.append(method)

    transport = StreamableHttpTransport(url, headers={header("CLAUDE_CONFIG_DIR"): home})
    async with Client(transport, mode=mode, message_handler=hear, cache=False) as client:

        async def ask() -> tuple[set[str], list[str]]:
            listed: set[str] = set()
            for _ in range(REQUESTS):
                listed = {str(resource.uri) for resource in await client.list_resources()}
            await asyncio.sleep(SETTLE)
            return listed, sorted(heard)

        yield ask


async def _client(url: str, home: str, mode: Mode) -> None:
    async with _asking(url, home, mode) as ask:
        while await asyncio.to_thread(sys.stdin.readline):
            listed, heard = await ask()
            print(json.dumps({"listed": sorted(listed), "heard": heard}), flush=True)


def _end(process: subprocess.Popen[str]) -> None:
    process.kill()
    process.communicate()


@asynccontextmanager
async def _opened(url: str, home: Path, mode: Mode) -> AsyncGenerator[Ask]:
    command = [sys.executable, "-m", "scripts.feature_checks.mcp_list_change", "--client", url, str(home), mode]
    process = owned_exec.piped(command, kind="bounded-child", env=os.environ, cwd=str(ROOT))
    asks, answers = process.stdin, process.stdout
    if asks is None or answers is None:
        raise RuntimeError("the client process has no pipes")

    async def ask() -> tuple[set[str], list[str]]:
        asks.write("\n")
        asks.flush()
        answer = json.loads(await asyncio.to_thread(answers.readline))
        return set(answer["listed"]), answer["heard"]

    try:
        yield ask
    finally:
        await asyncio.to_thread(_end, process)


@asynccontextmanager
async def _served(server: "FastMCP[Any]") -> AsyncGenerator[str]:
    """The server on its own port, started with the settings the installed one starts with."""
    from hooks.mcp import http_binding

    network = http_binding()
    serving = asyncio.create_task(server.run_http_async(transport="http", show_banner=False, **network))
    try:
        while not serving.done() and not mcp_daemon.port_open(network["host"], network["port"]):
            await asyncio.sleep(0.05)
        yield f"http://127.0.0.1:{network['port']}{network['path']}"
    finally:
        serving.cancel()
        with suppress(asyncio.CancelledError):
            await serving


async def _told(root: Path) -> bool:
    from fastmcp.server.providers import Provider

    from hooks.context import profile_chain
    from hooks.mcp import build_server
    from hooks.mcp._library import LIBRARY
    from scripts.mcp_serving import lifespan
    from scripts.profiles import doctrine

    bundle, home = root / "bundle", root / "home"
    layer = bundle / "profiles" / "sample"
    layer.mkdir(parents=True)
    (layer / "profile.yml").write_text("name: sample\n")
    sidecar = layer / "doctrine.yaml"
    first = "version: 1\nsections:\n  rule/one:\n    text: ONE\n"
    sidecar.write_text(first)
    index = home / doctrine.DIR / doctrine.INDEX
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": []}))
    rendered = index.read_bytes()
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["sample"], "profiles": "source"}))
    invalidated = asyncio.Event()

    class Observed(Provider):
        def invalidate(self) -> None:
            invalidated.set()

    env = {
        "HOME": str(root),
        "AGENTIHOOKS_HOME": str(root / "state"),
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home().resolve()),
        "AGENTIHOOKS_BUNDLE_PATH": str(bundle),
        "MCP_HOST": HOST,
        "MCP_PORT": str(_free_port()),
        "PATH": os.defpath,
    }
    with patch.dict(os.environ, env, clear=True):
        LIBRARY.home(home)
        server = build_server(["doctrine", "disclosure"])
        server.add_provider(Observed())
        async with (
            asyncio.timeout(TOLD_SECONDS),
            _served(server) as url,
            _opened(url, home, "legacy") as older,
            _opened(url, home, "auto") as newer,
        ):
            for listed, heard in await asyncio.gather(older(), newer()):
                if "doctrine://rule/one" not in listed or "doctrine://rule/new" in listed or heard:
                    return False
            await lifespan.changes(server).watching.wait()
            sidecar.write_text(first + "  rule/new:\n    text: NEW\n")
            await invalidated.wait()
            async with _asking(url, str(home), "legacy") as later:
                answers = [await ask() for ask in (older, newer, older, newer, later)]
            return (
                all("doctrine://rule/new" in listed for listed, _ in answers)
                and [heard for _, heard in answers] == [sorted(CHANGED)] * 4 + [[]]
                and index.read_bytes() == rendered
            )


def probe(root: Path) -> bool:
    from hooks.mcp._session import env_fallback_allowed, set_env_fallback_allowed

    allowed = env_fallback_allowed()
    set_env_fallback_allowed(False)
    try:
        return asyncio.run(_told(root))
    except TimeoutError:
        return False
    finally:
        set_env_fallback_allowed(allowed)


def read() -> bool:
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_list_change", folder],
            cwd=ROOT,
            env={
                "HOME": folder,
                "AGENTIHOOKS_HOME": folder,
                "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home().resolve()),
                "PATH": os.defpath,
            },
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    if sys.argv[1] == "--client":
        asyncio.run(_client(sys.argv[2], sys.argv[3], cast(Mode, sys.argv[4])))
    else:
        sys.exit(0 if probe(Path(sys.argv[1])) else 1)
