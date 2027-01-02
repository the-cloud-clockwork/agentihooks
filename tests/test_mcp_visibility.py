"""The tags of the served components, one visibility rule over them, and the hints and versions of the tools."""

import asyncio
import sys
from collections.abc import Awaitable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.mcp import _session
from hooks.mcp._tags import QUOTA
from tests.mcp_homes import caller, skill, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ASK = "anthropic/requiresUserInteraction"
SIZE = "anthropic/maxResultSizeChars"
SWARM = "x-agentihooks-swarm"
LANE = "x-agentihooks-swarm-lane"
PROFILE = "x-agentihooks-profile"
PERSON = {"x-agentihooks-target": "claude"}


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


async def _seen(server: Any, home: Path | None, sent: dict[str, str] | None = None) -> dict[str, bool]:
    async with caller(server, home, sent=sent) as client:
        return {
            "tools": "tagged_tool" in {found.name for found in await client.list_tools()},
            "resources": "tagged_one" in {found.name for found in await client.list_resources()},
            "templates": "tagged_many" in {found.name for found in await client.list_resource_templates()},
            "prompts": "tagged_prompt" in {found.name for found in await client.list_prompts()},
            "call": await _works(client.call_tool("tagged_tool")),
            "read": await _works(client.read_resource("tagged://one")),
            "read many": await _works(client.read_resource("tagged://many/x")),
            "prompt": await _works(client.get_prompt("tagged_prompt")),
            "read tool": await _works(client.call_tool("read_resource", {"uri": "tagged://one"})),
            "prompt tool": await _works(client.call_tool("get_prompt", {"name": "tagged_prompt"})),
        }


@pytest.mark.feature("mcp-caller-visibility")
@pytest.mark.parametrize(
    ("tags", "shown"),
    [
        ({"role:master"}, ["master"]),
        ({"role:master", "role:engineer"}, ["master", "engineer"]),
        ({"connector:brain"}, ["engineer"]),
        ({"connector:project-rules"}, ["master", "engineer"]),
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
    from fastmcp.server.providers import FastMCPProvider

    from scripts.mcp_serving.connectors import CallerConnector

    home = write_home(tmp_path / "broken", {"rule/one": "x"}, role="master", connectors=("probe",))
    (home / "doctrine" / "docs" / "000.md").unlink()
    server = _tagged({"role:master"})
    server.add_provider(CallerConnector("probe", FastMCPProvider(_tagged(set()))), namespace="probe")
    async with caller(server, home) as client:
        names = {found.name for found in await client.list_tools()}
    assert "tagged_tool" not in names and "read_resource" in names
    assert "probe_tagged_tool" not in names


@pytest.mark.feature("mcp-guarded-tool-marks")
@pytest.mark.parametrize(
    ("setting", "sent", "asks"),
    [
        ("", PERSON, True),
        ("", {}, False),
        ("", {**PERSON, SWARM: "demo"}, False),
        ("", {**PERSON, "x-agentihooks-agent-name": "engineer@323133-1"}, False),
        ("", {**PERSON, "x-agentihooks-worker-run": "1"}, False),
        ("true", PERSON, True),
        ("true", {**PERSON, SWARM: "demo"}, True),
        ("false", PERSON, False),
    ],
)
async def test_guarded_tools_are_destructive_and_conditions_never_ask(
    monkeypatch: pytest.MonkeyPatch, setting: str, sent: dict[str, str], asks: bool
) -> None:
    from hooks.mcp import build_server

    monkeypatch.setenv("AGENTIHOOKS_MCP_ASK_BEFORE_MUTATION", setting)
    async with caller(build_server(["conditions", "enforcement"]), None, sent=sent) as client:
        marks = {
            tool.name: (
                bool(tool.annotations and tool.annotations.destructive_hint),
                (tool.meta or {}).get(ASK) is True,
            )
            for tool in await client.list_tools()
        }
    assert {name: mark for name, mark in marks.items() if mark != (False, False)} == {
        "condition_set": (True, False),
        "condition_clear": (True, False),
        "enforcement_clear": (True, asks),
    }


@pytest.mark.feature("mcp-swarm-visibility")
@pytest.mark.parametrize(
    ("swarm", "shown"), [(None, False), ("", False), ("${AGENTIHOOKS_SWARM:-}", False), ("demo", True)]
)
async def test_a_swarm_component_is_listed_and_answered_only_for_a_request_that_names_its_swarm(
    swarm: str | None, shown: bool
) -> None:
    seen = await _seen(_tagged({"swarm"}), None, {} if swarm is None else {SWARM: swarm})
    assert seen == dict.fromkeys(seen, shown)


@pytest.mark.feature("mcp-swarm-visibility")
async def test_the_culture_of_a_swarm_is_offered_inside_a_swarm_only() -> None:
    from hooks.mcp import build_server

    async def offered(sent: dict[str, str]) -> tuple[set[str], set[str]]:
        async with caller(build_server(["culture"]), None, sent=sent) as client:
            templates = {found.name for found in await client.list_resource_templates()}
            return templates, {found.name for found in await client.list_prompts()}

    assert await offered({}) == (set(), set())
    assert await offered({SWARM: "demo"}) == ({"swarm_culture", "swarm_seat"}, {"swarm_culture"})


@pytest.mark.feature("mcp-profile-header-role")
@pytest.mark.parametrize(
    ("profile", "shown"),
    [
        ("master+brain", True),
        ("brain,master", True),
        ("engineer+brain", False),
        ("mastery", False),
        ("../roles/master", False),
        ("", False),
    ],
)
async def test_the_profile_header_names_the_role_where_the_home_names_none(profile: str, shown: bool) -> None:
    seen = await _seen(_tagged({"role:master"}), None, {PROFILE: profile})
    assert seen == dict.fromkeys(seen, shown)


@pytest.mark.feature("documentation-doctrine-reading-only")
async def test_documentation_caller_can_read_but_cannot_call_other_tools(tmp_path: Path) -> None:
    home = write_home(tmp_path / "documentation", {}, role="documentation")
    server = _tagged(set())
    seen = await _seen(server, home)
    assert not seen["tools"]
    assert not seen["call"]
    assert all(value for name, value in seen.items() if name not in {"tools", "call"})
    async with caller(server, home) as client:
        names = {tool.name for tool in await client.list_tools()}
    assert names == {"list_resources", "read_resource", "list_prompts", "get_prompt"}


@pytest.mark.feature("mcp-profile-header-role")
async def test_the_role_of_the_home_wins_over_the_profile_header(tmp_path: Path) -> None:
    home = write_home(tmp_path / "engineer", {"rule/one": "e"}, role="engineer")
    seen = await _seen(_tagged({"role:master"}), home, {PROFILE: "master+brain"})
    assert seen == dict.fromkeys(seen, False)


def _tags_of(component: Any) -> set[str]:
    return set(((component.meta or {}).get("fastmcp") or {}).get("tags") or ())


@pytest.mark.feature("mcp-component-tags")
async def test_every_component_carries_the_tags_of_its_category() -> None:
    from hooks.mcp import build_server
    from hooks.mcp.tools import ALL_CATEGORIES

    found: dict[str, set[str]] = {}
    for category in ALL_CATEGORIES:
        async with caller(build_server([category]), None, sent={SWARM: "demo"}) as client:
            found.update({tool.name: _tags_of(tool) for tool in await client.list_tools()})
            if category == "culture":
                components = [*await client.list_resource_templates(), *await client.list_prompts()]
                assert [_tags_of(one) for one in components] == [{"swarm"}] * 3
    operator = {name for name in found if name.startswith(("enforcement_", "condition_"))}
    old = {"brain_refresh", "brain_status"}
    documents = {"doctrine_reload"}
    assert len(operator) == 8 and {"channel_publish", "timer_add", "cron_add", "stopwatch_start"} <= set(found)
    assert {name: tags for name, tags in found.items() if tags} == {
        **dict.fromkeys(operator, {"operator"}),
        **dict.fromkeys(old, {"deprecated"}),
        **dict.fromkeys(documents, {"doctrine"}),
    }


@pytest.mark.feature("mcp-component-tags")
async def test_no_removed_doctrine_tool_reaches_a_plain_or_a_master_home(tmp_path: Path) -> None:
    from hooks.mcp import build_server

    removed = {"doctrine_read", "doctrine_lookup", "doctrine_index", "doctrine_brief"}
    plain = write_home(tmp_path / "plain", {"rule/one": "x"})
    master = write_home(tmp_path / "master", {"rule/one": "x"}, role="master")
    for home in (plain, master):
        async with caller(build_server(), home) as client:
            names = {tool.name for tool in await client.list_tools()}
        assert names.isdisjoint(removed)


@pytest.mark.feature("mcp-served-content-tags")
@pytest.mark.parametrize(
    ("role", "named"), [("master", {"role:cicd", "role:master"}), ("engineer", set[str]()), ("", set[str]())]
)
async def test_what_a_home_serves_says_what_it_is_and_for_which_roles_it_was_written(
    tmp_path: Path, role: str, named: set[str]
) -> None:
    from hooks.mcp import build_server

    home = write_home(
        tmp_path / "home",
        {"MANIFESTO#1": "## 1. First\n", "rule/one": "x", "skill/handoff": skill("handoff")},
        role=role,
        assets={"skill/handoff": {"templates/handoff.md": "# Handoff\n"}},
        roles={"MANIFESTO#1": ["cicd", "master"]},
    )
    async with caller(build_server(["disclosure"]), home) as client:
        served = {str(found.uri): _tags_of(found) for found in await client.list_resources()}
        templates = [_tags_of(found) for found in await client.list_resource_templates()]
        read = await _works(client.read_resource("doctrine://docs/MANIFESTO%231"))
    assert served == {
        "doctrine://index": {"doctrine"},
        "doctrine://docs/MANIFESTO%231": {"doctrine", *named},
        "doctrine://manifesto/manifesto": {"doctrine", *named},
        "doctrine://manifesto/1": {"doctrine", *named},
        "doctrine://docs/rule/one": {"doctrine"},
        "doctrine://rule/one": {"doctrine"},
        "doctrine://docs/skill/handoff": {"doctrine"},
        "doctrine://skill/handoff": {"doctrine"},
        "doctrine://assets/skill/handoff/templates/handoff.md": {"template"},
        "skill://handoff/SKILL.md": {"skill"},
        "skill://handoff/_manifest": {"skill"},
        "skill://_front_door": {"skill"},
        **(
            {"template://index": {"template"}} | {uri: {"template"} for uri in served if uri.startswith("template://")}
            if role
            else {}
        ),
    }
    assert templates == [{"doctrine"}] * 3 + ([{"template"}] if role else []) and read


@pytest.mark.feature("mcp-lane-visibility")
@pytest.mark.parametrize(
    ("tags", "sent", "shown"),
    [
        ({"master"}, {PROFILE: "master+brain"}, True),
        ({"master"}, {LANE: "master"}, True),
        ({"master"}, {LANE: "slave"}, True),
        ({"master"}, {LANE: "eng", PROFILE: "engineer"}, False),
        ({"master"}, {}, False),
        ({"ci"}, {LANE: "ci"}, True),
        ({"ci"}, {PROFILE: "cicd"}, True),
        ({"ci"}, {LANE: "master"}, False),
        ({"doctor"}, {SWARM: "rig-doctor"}, True),
        ({"doctor"}, {SWARM: "rig"}, False),
        ({"role:engineer", "master"}, {PROFILE: "engineer"}, True),
        ({"role:engineer", "master"}, {LANE: "master"}, True),
        ({"role:engineer", "master"}, {LANE: "ci"}, False),
        ({QUOTA, "sampling"}, {}, True),
    ],
)
async def test_a_component_for_a_master_the_ci_or_a_doctor_is_shown_by_lane_role_and_swarm(
    tags: set[str], sent: dict[str, str], shown: bool
) -> None:
    seen = await _seen(_tagged(tags), None, sent)
    assert seen == dict.fromkeys(seen, shown)


@pytest.mark.feature("mcp-result-size-hint")
async def test_two_tools_and_no_other_ask_the_client_to_keep_a_long_answer_out_of_the_context() -> None:
    from hooks.mcp import build_server

    async with caller(build_server(), None) as client:
        sizes = {tool.name: (tool.meta or {}).get(SIZE) for tool in await client.list_tools()}
    assert {name: size for name, size in sizes.items() if size} == {
        "connector_status": 8_000,
        "read_resource": 8_000,
    }


@pytest.mark.feature("mcp-version-policy")
async def test_the_highest_version_is_served_and_an_older_one_only_when_pinned() -> None:
    from hooks.mcp import _tools, build_server, tool_names

    server = build_server(["disclosure"])
    for version in ("1", "2"):

        def pair(answer: str = version) -> str:
            """Say which version answers."""
            return answer

        _tools.tool(server, name="pair", version=version)(pair)
    async with caller(server, None) as client:
        listed = [tool for tool in await client.list_tools() if tool.name == "pair"]
        answers = [await client.call_tool("pair", version=version) for version in (None, "2", "1")]
    said = [getattr(answer.content[0], "text", None) for answer in answers]
    assert [tool.meta["fastmcp"]["version"] for tool in listed if tool.meta] == ["2"]
    assert said == ["2", "2", "1"]
    assert (await asyncio.to_thread(tool_names, server)).count("pair") == 1


@pytest.mark.feature("mcp-deprecated-alias")
async def test_a_deprecated_name_answers_as_the_new_tool_and_names_it() -> None:
    from hooks.mcp import _tags, _tools, build_server
    from scripts import mcp_client

    server = build_server(["disclosure"])

    def fresh(word: str) -> str:
        """Say a word twice."""
        return word * 2

    _tools.tool(server, reads=True, tags={"swarm"})(fresh)
    _tags.deprecated_alias(server, "stale", "fresh")
    async with caller(server, None, sent={SWARM: "demo"}) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        said = mcp_client.texts(await client.call_tool_mcp("stale", {"word": "ab"}))[0]
    old, new = tools["stale"], tools["fresh"]
    assert said == "abab"
    assert old.input_schema == new.input_schema and old.annotations == new.annotations
    assert old.description == "Deprecated: use fresh. Say a word twice."
    assert _tags_of(old) == {"swarm", "deprecated"} and _tags_of(new) == {"swarm"}
    assert (old.meta or {})[_tags.REPLACED_BY] == "fresh" and _tags.REPLACED_BY not in (new.meta or {})
    async with caller(server, None) as client:
        assert not {"stale", "fresh"} & {tool.name for tool in await client.list_tools()}
        assert not await _works(client.call_tool("stale", {"word": "ab"}))


@pytest.mark.feature("mcp-deprecated-alias")
@pytest.mark.parametrize(
    ("old", "new", "asks"),
    [("enforcement_drop", "enforcement_clear", True), ("condition_clear", "enforcement_list", False)],
)
async def test_a_deprecated_name_stays_guarded_when_it_or_the_new_name_is(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str, asks: bool
) -> None:
    from hooks.mcp import _tags, build_server, enforcement
    from hooks.mcp.tools import CATEGORY_MODULES

    def register(mcp: Any) -> None:
        enforcement.register(mcp)
        _tags.deprecated_alias(mcp, old, new)

    monkeypatch.setitem(sys.modules, "tests.renamed", SimpleNamespace(register=register))
    monkeypatch.setitem(CATEGORY_MODULES, "renamed", "tests.renamed")
    server = build_server(["renamed"])
    async with caller(server, None, sent=PERSON) as client:
        tool = next(tool for tool in await client.list_tools() if tool.name == old)
    assert tool.annotations and tool.annotations.destructive_hint
    assert (ASK in (tool.meta or {})) is asks


@pytest.mark.feature("mcp-session-tags-command")
def test_the_command_prints_the_tags_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import install, mcp_tags

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.setattr("sys.argv", ["agentihooks", "mcp", "tags"])

    def printed() -> list[str]:
        with pytest.raises(SystemExit) as ended:
            install.main()
        assert ended.value.code == 0
        return capsys.readouterr().out.splitlines()

    assert printed() == [mcp_tags.NONE]
    home = write_home(tmp_path / "home", {"rule/one": "e"}, role="engineer", connectors=("brain",))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    assert printed() == ["connector:brain", "connector:project-rules", "role:engineer", "swarm"]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo-doctor")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_LANE", "ci")
    assert printed() == ["ci", "connector:brain", "connector:project-rules", "doctor", "role:engineer", "swarm"]
