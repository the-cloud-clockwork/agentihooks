import json
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import build_server

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hooks import common, config

    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(common, "LOG_FILE", str(tmp_path / "hooks.log"))
    monkeypatch.setattr(common, "LOG_ENABLED", True)
    for key in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_MCP_LOG"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.feature("mcp-middleware-observability")
async def test_a_hundred_thousand_character_answer_is_cut_with_the_notice() -> None:
    from fastmcp import Client

    from scripts.mcp_serving.limits import CUT

    server = build_server([])

    @server.tool(output_schema=None)
    def large() -> str:
        return "x" * 100_000

    async with Client(server) as client:
        answer = await client.call_tool("large", {})
    text = "".join(block.text for block in answer.content if block.type == "text")
    assert len(text) <= 80_000
    assert text.endswith(CUT)


@pytest.mark.feature("mcp-middleware-observability")
async def test_resource_pages_have_fifty_items_and_the_client_collects_every_page() -> None:
    from fastmcp import Client

    server = build_server([])

    def read() -> str:
        return "resource text"

    for number in range(101):
        server.resource(f"test://page/{number}", name=f"r{number}")(read)

    async with Client(server) as client:
        first = await client.list_resources_mcp()
        assert len(first.resources) == 50 and first.next_cursor
        second = await client.list_resources_mcp(cursor=first.next_cursor)
        assert len(second.resources) == 50 and second.next_cursor
        last = await client.list_resources_mcp(cursor=second.next_cursor)
        assert len(last.resources) == 1 and last.next_cursor is None
        all_resources = await client.list_resources()
    assert len({str(resource.uri) for resource in all_resources}) == 101


@pytest.mark.parametrize("flag", [None, "0", "true", "1"])
@pytest.mark.feature("mcp-middleware-observability")
async def test_logging_and_timing_are_enabled_only_by_one(monkeypatch: pytest.MonkeyPatch, flag: str | None) -> None:
    from fastmcp.server.middleware.logging import LoggingMiddleware
    from fastmcp.server.middleware.timing import TimingMiddleware

    if flag is not None:
        monkeypatch.setenv("AGENTIHOOKS_MCP_LOG", flag)
    server = build_server([])
    assert any(isinstance(item, LoggingMiddleware) for item in server.middleware) is (flag == "1")
    assert any(isinstance(item, TimingMiddleware) for item in server.middleware) is (flag == "1")


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.feature("mcp-middleware-observability")
async def test_server_failures_use_the_mcp_log_without_argument_or_exception_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, enabled: bool
) -> None:
    from fastmcp import Client

    if enabled:
        monkeypatch.setenv("AGENTIHOOKS_MCP_LOG", "1")
    server = build_server([])
    planted = "private-example-value"

    @server.resource("broken://one/{value}")
    def broken(value: str) -> str:
        raise RuntimeError(value)

    async with Client(server) as client:
        with pytest.raises(Exception):
            await client.read_resource(f"broken://one/{planted}")
    log_path = tmp_path / "logs" / "mcp.log"
    assert log_path.exists()
    text = log_path.read_text()
    assert planted not in text
    records = [json.loads(line) for line in text.splitlines()]
    assert any(record["message"] == "MCP request failed" for record in records)
    if enabled:
        assert any("duration_ms" in record["message"] for record in records)
        assert any("event=request_start" in record["message"] for record in records)


@pytest.mark.feature("mcp-middleware-observability")
async def test_the_log_names_the_tool_or_the_document_read_and_no_other_argument(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fastmcp import Client

    monkeypatch.setenv("AGENTIHOOKS_MCP_LOG", "1")
    server = build_server([])

    @server.tool
    def other(id: str) -> str:
        return id

    @server.resource("doctrine://{name}")
    def document(name: str) -> str:
        return name

    async with Client(server) as client:
        await client.call_tool("other", {"id": "private-example-value"})
        await client.read_resource("doctrine://CI-MANIFESTO")
        await client.read_resource("doctrine://private=example")
    text = (tmp_path / "logs" / "mcp.log").read_text()
    starts = [json.loads(line)["message"] for line in text.splitlines()]
    targets = [
        part for message in starts if "event=request_start" in message for part in message.split() if "target=" in part
    ]
    assert targets == [
        "target=other",
        "target=doctrine://CI-MANIFESTO",
        "target=doctrine://",
    ]
    assert "private" not in text


@pytest.mark.feature("mcp-middleware-observability")
async def test_the_log_names_the_document_of_a_real_doctrine_resource_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from collections import OrderedDict

    from hooks.mcp import _library, _session
    from tests.mcp_homes import caller, write_home

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(_library.LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(_library.LIBRARY, "_changed", set())
    monkeypatch.setattr(_library.LIBRARY, "_left", {})
    monkeypatch.setenv("AGENTIHOOKS_MCP_LOG", "1")
    home = write_home(tmp_path / "home", {"rule/one": "# One rule\nRULE\n"})
    server = build_server(["doctrine", "disclosure"])

    async with caller(server, home) as client:
        await client.read_resource("doctrine://docs/rule/one")
    text = (tmp_path / "logs" / "mcp.log").read_text()
    starts = [json.loads(line)["message"] for line in text.splitlines()]
    targets = [
        part for message in starts if "event=request_start" in message for part in message.split() if "target=" in part
    ]
    assert "target=doctrine://docs/rule/one" in targets


@pytest.mark.parametrize("operation", ["connector_refresh", "doctrine_reload"])
@pytest.mark.feature("mcp-middleware-observability")
async def test_refresh_tools_report_progress_and_context_diagnostics(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    from fastmcp import Client
    from mcp.types import TextContent

    from hooks.mcp import connectors
    from scripts.mcp_serving import watch

    monkeypatch.setattr(connectors, "connector_refresh", lambda *_: json.dumps({"success": True, "text": "feed"}))
    refreshed: list[Any] = []

    async def reload(server: Any) -> bool:
        refreshed.append(server)
        return True

    monkeypatch.setattr(watch, "refresh", reload)
    server = build_server(["connectors", "doctrine"])
    progress: list[tuple[float, float | None, str | None]] = []
    messages: list[tuple[str, str]] = []

    async def hear(done: float, total: float | None, message: str | None) -> None:
        progress.append((done, total, message))

    async def log(message: Any) -> None:
        messages.append((message.level, message.data["msg"]))

    async with Client(server, mode="legacy", progress_handler=hear, log_handler=log) as client:
        await client.set_logging_level("debug")
        arguments = {"name": "agentibrain"} if operation == "connector_refresh" else {}
        answer = await client.call_tool(operation, arguments)
    assert isinstance(answer.content[0], TextContent)
    assert json.loads(answer.content[0].text)["success"] is True
    assert [(done, total) for done, total, _ in progress] == [(0, 1), (1, 1)]
    assert all(message for _, _, message in progress)
    assert {level for level, _ in messages} >= {"info", "debug"}
    if operation == "doctrine_reload":
        assert refreshed == [server]


@pytest.mark.feature("mcp-middleware-observability")
async def test_http_list_answers_advertise_private_cache_lifetimes() -> None:
    from fastmcp import Client
    from fastmcp.utilities.tests import asgi_client
    from mcp.types import TextResourceContents

    server = build_server([])
    values = ["one"]

    @server.resource("changing://one")
    def read() -> str:
        return values[-1]

    async with Client(server, mode="2026-07-28") as memory:
        assert (await memory.list_resources_mcp()).ttl_ms == 0

    async with asgi_client(server, mode="2026-07-28", cache=True) as client:
        results = [
            await client.list_tools_mcp(),
            await client.list_resources_mcp(),
            await client.list_resource_templates_mcp(),
            await client.list_prompts_mcp(),
        ]
        for result in results:
            assert result.ttl_ms > 0
            assert result.cache_scope == "private"
        assert await client.list_resources() == await client.list_resources()
        first = await client.read_resource_mcp("changing://one")
        assert first.ttl_ms == 0
        values.append("two")
        second = await client.read_resource_mcp("changing://one")
        assert isinstance(first.contents[0], TextResourceContents)
        assert isinstance(second.contents[0], TextResourceContents)
        assert first.contents[0].text == "one"
        assert second.contents[0].text == "two"
