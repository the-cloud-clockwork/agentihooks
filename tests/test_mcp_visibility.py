"""One visibility rule over list, read, call and prompt, and the marks of the guarded tools."""

from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _session
from tests.mcp_homes import caller, reply, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ASK = "anthropic/requiresUserInteraction"


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    for name in ("ALLOWED_TOOLS", "AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION"):
        monkeypatch.delenv(name, raising=False)


def _tagged(tags: set[str]) -> Any:
    from hooks.mcp import build_server

    server = build_server(["disclosure"])

    @server.tool(name="tagged_tool", tags=tags)
    def pong() -> str:
        return "pong"

    @server.resource("tagged://one", name="tagged_one", tags=tags)
    def one() -> str:
        return "one"

    @server.resource("tagged://many/{key}", name="tagged_many", tags=tags)
    def many(key: str) -> str:
        return key

    @server.prompt(name="tagged_prompt", tags=tags)
    def hello() -> str:
        return "hello"

    return server


async def _works(request: Awaitable[object]) -> bool:
    from fastmcp.exceptions import ToolError
    from mcp import MCPError

    try:
        await request
    except (MCPError, ToolError):
        return False
    return True


async def _seen(server: Any, home: Path | None) -> dict[str, bool]:
    async with caller(server, home) as client:
        return {
            "tools": "tagged_tool" in {found.name for found in await client.list_tools()},
            "resources": "tagged_one" in {found.name for found in await client.list_resources()},
            "templates": "tagged_many" in {found.name for found in await client.list_resource_templates()},
            "prompts": "tagged_prompt" in {found.name for found in await client.list_prompts()},
            "call": await _works(client.call_tool("tagged_tool")),
            "read": await _works(client.read_resource("tagged://one")),
            "read many": await _works(client.read_resource("tagged://many/x")),
            "prompt": await _works(client.get_prompt("tagged_prompt")),
            "read tool": (await reply(client, "resource_read", uri="tagged://one"))["success"],
            "prompt tool": (await reply(client, "prompt_get", name="tagged_prompt"))["success"],
        }


@pytest.mark.feature("mcp-caller-visibility")
@pytest.mark.parametrize(
    ("tags", "shown"),
    [
        ({"role:master"}, ["master"]),
        ({"role:master", "role:engineer"}, ["master", "engineer"]),
        ({"connector:brain"}, ["engineer"]),
        ({"connector:brain", "role:master"}, []),
        ({"other"}, ["master", "engineer", "nobody"]),
    ],
)
async def test_a_tag_shows_or_hides_a_component_on_every_operation(
    tmp_path: Path, tags: set[str], shown: list[str]
) -> None:
    homes = {
        "master": write_home(tmp_path / "master", {"rule/one": "m"}, role="master"),
        "engineer": write_home(tmp_path / "engineer", {"rule/one": "e"}, role="engineer", connectors=("brain",)),
        "nobody": None,
    }
    server = _tagged(tags)
    for name, home in homes.items():
        seen = await _seen(server, home)
        assert seen == dict.fromkeys(seen, name in shown), name


@pytest.mark.feature("mcp-caller-visibility")
async def test_a_broken_home_shows_no_tagged_component_and_keeps_the_others(tmp_path: Path) -> None:
    home = write_home(tmp_path / "broken", {"rule/one": "x"}, role="master")
    (home / "doctrine" / "docs" / "000.md").unlink()
    async with caller(_tagged({"role:master"}), home) as client:
        names = {found.name for found in await client.list_tools()}
    assert "tagged_tool" not in names and "resource_read" in names


@pytest.mark.feature("mcp-guarded-tool-marks")
async def test_the_guarded_tools_are_marked_destructive_and_ask_the_user_only_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.mcp import build_server
    from scripts.mcp_serving.visibility import GUARDED

    async def marks() -> dict[str, tuple[bool, bool]]:
        async with caller(build_server(["conditions"]), None) as client:
            return {
                tool.name: (
                    bool(tool.annotations and tool.annotations.destructive_hint),
                    (tool.meta or {}).get(ASK) is True,
                )
                for tool in await client.list_tools()
            }

    quiet = await marks()
    monkeypatch.setenv("AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION", "true")
    asking = await marks()
    assert GUARDED == {"condition_set", "condition_clear"}
    assert {quiet[name] for name in GUARDED} == {(True, False)}
    assert {asking[name] for name in GUARDED} == {(True, True)}
    assert quiet["condition_list"] == asking["condition_list"] == (False, False)
