"""The four FastMCP tools a session without resources or prompts reads them through."""

import json
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _session
from hooks.mcp._library import LIBRARY
from scripts import mcp_client
from tests.mcp_homes import caller, skill, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

BRIDGE = {"list_resources", "read_resource", "list_prompts", "get_prompt"}
REMOVED = {"resource_list", "resource_read", "prompt_get"}
RULES = "doctrine://docs/rule/"


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    docs = {"rule/one": "The first rule.", "skill/handoff": skill("handoff", "Six headings.")}
    return write_home(tmp_path / "home", docs, role="engineer")


def _session_of(target: str, home: Path) -> Any:
    """A client with the identity headers an agent of this harness sends."""
    from hooks.mcp import build_server

    variable = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}[target]
    sent = {
        _session.header(variable): str(home),
        "x-agentihooks-target": target,
        "x-agentihooks-agent-name": "engineer@323133-1",
    }
    return caller(build_server(), None, sent=sent)


async def _said(client: Any, tool: str, **arguments: Any) -> list[str]:
    answer = await client.call_tool_mcp(tool, arguments)
    assert not answer.is_error, answer
    assert answer.structured_content is None
    return mcp_client.texts(answer)


async def _refused(client: Any, tool: str, **arguments: Any) -> str:
    answer = await client.call_tool_mcp(tool, arguments)
    assert answer.is_error, answer
    return mcp_client.texts(answer)[0]


@pytest.mark.feature("mcp-bridge-tools")
@pytest.mark.parametrize("target", ["claude", "codex"])
async def test_a_session_reads_a_skill_a_section_and_a_prompt_through_the_four_and_is_offered_no_copy(
    target: str, home: Path
) -> None:
    from scripts.mcp_serving.bridge import BOUNDED

    async with _session_of(target, home) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        found = json.loads((await _said(client, "list_resources", prefix="skill://handoff/SKILL"))[0])
        body = await _said(client, "read_resource", uri=found[0]["uri"])
        section = await _said(client, "read_resource", uri=f"{RULES}one")
        prompts = {row["name"]: row for row in json.loads((await _said(client, "list_prompts"))[0])}
        prompt = json.loads((await _said(client, "get_prompt", name="handoff", arguments={"request": "the work"}))[0])
    assert tools.keys() >= BRIDGE == BOUNDED.keys()
    assert not REMOVED & tools.keys()
    assert all(tools[name].annotations and tools[name].annotations.read_only_hint for name in BRIDGE)
    assert all(tools[name].output_schema is None for name in BRIDGE)
    assert {name for name in BRIDGE if (tools[name].meta or {}).get("anthropic/alwaysLoad")} == {
        "list_resources",
        "read_resource",
    }
    assert (tools["read_resource"].meta or {})["anthropic/maxResultSizeChars"] == 8_000
    assert body == [skill("handoff", "Six headings.")]
    assert section == ["The first rule."]
    assert [argument["name"] for argument in prompts["handoff"]["arguments"]] == ["request"]
    assert "Asked for: the work" in prompt["messages"][0]["content"]


@pytest.mark.feature("mcp-bridge-tools")
async def test_a_list_that_fits_has_no_note_and_a_page_past_the_end_says_how_many_there_are(tmp_path: Path) -> None:
    home = write_home(tmp_path / "wide", {f"rule/r{number:03d}": f"text {number}" for number in range(50)})
    async with _session_of("claude", home) as client:
        whole = await _said(client, "list_resources", prefix=RULES)
        past = await _said(client, "list_resources", prefix=RULES, page=2)
        first = await _said(client, "list_resources", prefix=RULES, page=0)
        templates = json.loads((await _said(client, "list_resources", prefix="doctrine://docs/{"))[0])
    assert len(whole) == 1 and len(json.loads(whole[0])) == 50
    assert past == ["[]", "[page 2 of 1, 50 in all]"]
    assert first == whole
    assert [row["uri_template"] for row in templates] == ["doctrine://docs/{id*}{?offset,limit,etag}"]


@pytest.mark.feature("mcp-bridge-tools")
async def test_a_text_of_one_piece_comes_whole_and_one_character_more_names_the_rest(tmp_path: Path) -> None:
    home = write_home(tmp_path / "long", {"rule/fits": "x" * 40_000, "rule/over": "x" * 40_000 + "y"})
    async with _session_of("claude", home) as client:
        fits = await _said(client, "read_resource", uri=f"{RULES}fits")
        over = await _said(client, "read_resource", uri=f"{RULES}over")
        rest = await _said(client, "read_resource", uri=f"{RULES}over", offset=40_000)
        before = await _said(client, "read_resource", uri=f"{RULES}over", offset=-5)
    assert fits == ["x" * 40_000]
    assert over == ["x" * 40_000, "[cut at character 40000 of 40001: read on with offset=40000]"]
    assert rest == ["y"]
    assert before == over


@pytest.mark.feature("mcp-bridge-tools")
async def test_what_is_not_there_is_named_in_the_error(home: Path) -> None:
    async with _session_of("claude", home) as client:
        resource = await _refused(client, "read_resource", uri="skill://nope/SKILL.md")
        prompt = await _refused(client, "get_prompt", name="nope")
        nearest = await _refused(client, "read_resource", uri=f"{RULES}on")
    assert resource == "Unknown resource: 'skill://nope/SKILL.md'"
    assert prompt == "Unknown prompt: 'nope'"
    assert "nearest: rule/one" in nearest


@pytest.mark.feature("mcp-bridge-tools")
async def test_the_four_show_only_what_the_role_of_the_caller_may_see(tmp_path: Path) -> None:
    from hooks.mcp import build_server

    server = build_server(["disclosure"])

    @server.resource("tagged://one", name="tagged_one", tags={"role:master"})
    def one() -> str:
        return "one"

    @server.prompt(name="tagged_prompt", tags={"role:master"})
    def hello() -> str:
        return "hello"

    master = write_home(tmp_path / "master", {"rule/one": "m"}, role="master")
    engineer = write_home(tmp_path / "engineer", {"rule/one": "e"}, role="engineer")
    seen: list[list[str]] = []
    for home in (master, engineer):
        async with caller(server, home) as client:
            resources = json.loads((await _said(client, "list_resources", prefix="tagged://"))[0])
            prompts = json.loads((await _said(client, "list_prompts"))[0])
            seen.append([row["name"] for row in [*resources, *prompts]])
    async with caller(server, engineer) as client:
        resource = await _refused(client, "read_resource", uri="tagged://one")
        prompt = await _refused(client, "get_prompt", name="tagged_prompt")
    assert seen == [["tagged_one", "tagged_prompt"], []]
    assert (resource, prompt) == ("Unknown resource: 'tagged://one'", "Unknown prompt: 'tagged_prompt'")
