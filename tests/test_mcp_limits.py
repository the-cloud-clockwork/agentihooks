"""What bounds a caller of the shared MCP server: answer size, request rate and what a failure leaves in the log."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _session
from tests.mcp_homes import caller, text_of, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

PLANTED = "never-show-this"


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.delenv("ALLOWED_TOOLS", raising=False)


@pytest.mark.feature("mcp-server-limits")
async def test_an_answer_over_the_limit_comes_back_cut_and_says_so() -> None:
    from hooks.mcp import build_server

    server = build_server([])

    @server.tool(output_schema=None)
    def long(size: int) -> str:
        return "x" * size

    async with caller(server, None) as client:
        cut = await text_of(client, "long", size=90_000)
        whole = await text_of(client, "long", size=70_000)
    assert cut.endswith("x\n\n[cut at 80,000 characters: ask for a smaller part]")
    assert 79_000 < len(cut) <= 80_000
    assert whole == "x" * 70_000


@pytest.mark.feature("mcp-server-limits")
async def test_one_caller_over_its_rate_is_refused_and_another_is_not(tmp_path: Path) -> None:
    from fastmcp import Client, FastMCP

    from scripts.mcp_serving.limits import HttpRateLimit

    homes = [write_home(tmp_path / name, {"rule/one": name}) for name in ("first", "second")]
    server: FastMCP[Any] = FastMCP("limited", middleware=[HttpRateLimit(per_second=0.001, burst=8)])
    server.tool(lambda: "pong", name="ping")

    async with caller(server, homes[0]) as busy:
        with pytest.raises(Exception, match="Rate limit exceeded"):
            for _ in range(20):
                await busy.list_tools()
    async with caller(server, homes[1]) as calm:
        assert [tool.name for tool in await calm.list_tools()] == ["ping"]
    async with Client(server, cache=False) as inside:
        for _ in range(20):
            await inside.list_tools()


@pytest.mark.feature("mcp-server-limits")
async def test_a_failure_is_logged_without_its_message_or_arguments_and_masked_to_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.mcp import build_server
    from scripts.mcp_serving import limits

    lines: list[tuple[str, dict[str, Any]]] = []

    def keep(message: str, payload: dict[str, Any]) -> None:
        lines.append((message, payload))

    monkeypatch.setattr(limits, "log", keep)
    server = build_server([])

    @server.tool(output_schema=None)
    def broken(value: str) -> str:
        raise RuntimeError(f"failed with {value}")

    @server.resource("broken://one/{value}")
    def broken_resource(value: str) -> str:
        raise RuntimeError(f"failed with {value}")

    async with caller(server, None) as client:
        answer: Any = await client.call_tool_mcp("broken", {"value": PLANTED})
        with pytest.raises(Exception) as raised:
            await client.read_resource("broken://one/two?extra=three")
    assert answer.is_error is True
    assert PLANTED not in answer.content[0].text
    assert "failed with" not in str(raised.value)
    assert PLANTED not in json.dumps(lines) and "three" not in json.dumps(lines)
    asked = [(row["method"], row["component"]) for _, row in lines]
    assert ("tools/call", "broken") in asked and ("resources/read", "resource") in asked
    assert all(set(row) == {"method", "component", "error", "ms"} for _, row in lines)


@pytest.mark.feature("mcp-server-limits")
async def test_a_failed_list_request_is_logged_with_no_component(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import FastMCP
    from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

    from scripts.mcp_serving import limits

    lines: list[dict[str, Any]] = []

    def keep(_message: str, payload: dict[str, Any]) -> None:
        lines.append(payload)

    class Broken(Middleware):
        async def on_list_tools(self, context: MiddlewareContext[Any], call_next: CallNext[Any, Any]) -> Any:
            raise RuntimeError(PLANTED)

    monkeypatch.setattr(limits, "log", keep)
    server: FastMCP[Any] = FastMCP("broken list", middleware=[limits.FailureLog(), Broken()])
    async with caller(server, None) as client:
        with pytest.raises(Exception):
            await client.list_tools()
    assert ("tools/list", "", "RuntimeError") in [(row["method"], row["component"], row["error"]) for row in lines]
    assert PLANTED not in json.dumps(lines)


@pytest.mark.feature("mcp-server-limits")
async def test_a_culture_refusal_still_names_what_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.mcp import build_server, culture

    monkeypatch.setattr(culture, "_store", object)
    async with caller(build_server(["culture"]), None, sent={"x-agentihooks-swarm": "demo"}) as client:
        with pytest.raises(Exception, match="swarm_culture needs engine"):
            await client.get_prompt("swarm_culture", {"seat": "eng-1"})
        with pytest.raises(Exception, match="x@other is not a seat of swarm demo"):
            await client.read_resource("swarm://demo/seats/x@other")


ARENAS = """
import ctypes, sys, threading

import hooks.mcp as server


class Busy:
    def run(self, **_: object) -> None:
        libc, together = ctypes.CDLL(None), threading.Barrier(12)
        libc.fopen.restype = ctypes.c_void_p

        def allocate() -> None:
            held = [bytes(50_000) for _ in range(20)]
            together.wait()
            del held

        threads = [threading.Thread(target=allocate) for _ in range(12)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        out = ctypes.c_void_p(libc.fopen(sys.argv[1].encode(), b"w"))
        libc.malloc_info(0, out)
        libc.fclose(out)


server._ready = lambda transport: Busy()
server.serve()
"""


@pytest.mark.feature("mcp-server-memory")
def test_the_threads_of_the_server_share_two_arenas(tmp_path: Path) -> None:
    told = tmp_path / "arenas.xml"
    env = {name: value for name, value in os.environ.items() if name != "MALLOC_ARENA_MAX"}
    subprocess.run([sys.executable, "-c", ARENAS, str(told)], env=env, check=True, timeout=60)
    assert 1 <= told.read_text().count("<heap nr=") <= 2
