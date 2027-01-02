"""Connectors on the shared server: their tools and content under their own name, and the two generic tools."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from urllib.parse import quote

import pytest

from hooks.connectors.contract import Block
from hooks.connectors.host import Caller
from hooks.mcp import _session, connectors
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake
from tests.mcp_homes import caller, read_text, reply, text_of

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.delenv("ALLOWED_TOOLS", raising=False)


def _server() -> Any:
    from hooks.mcp import build_server

    return build_server(["connectors", "channels"])


def _remote() -> Any:
    """Another server with one component of each kind, and a tool that tells which headers reached it."""
    from fastmcp import FastMCP

    remote = FastMCP("remote")

    @remote.tool
    def ping() -> str:
        return "pong"

    @remote.resource("notes://today")
    def today() -> str:
        return "note"

    @remote.resource("notes://day/{day}")
    def on(day: str) -> str:
        return day

    @remote.prompt
    def hello() -> str:
        return "hello"

    return remote


class Offers(Fake):
    def provider(self) -> Any:
        return _remote()


class Forwards(Fake):
    def proxy(self) -> Any:
        return _remote()


class Fails(Fake):
    def provider(self) -> Any:
        raise RuntimeError("no provider")


async def _seen(client: Any) -> dict[str, set[str]]:
    return {
        "tools": {tool.name for tool in await client.list_tools() if tool.name.endswith("ping")},
        "resources": {str(found.uri) for found in await client.list_resources()},
        "templates": {found.uri_template for found in await client.list_resource_templates()},
        "prompts": {found.name for found in await client.list_prompts()},
    }


@pytest.mark.feature("connector-mounts")
@pytest.mark.parametrize("kind", [Offers, Forwards])
async def test_a_connector_serves_under_its_name_only_the_callers_whose_home_names_it(
    kind: type[Fake], home: Homes, install: Install, tmp_path: Path
) -> None:
    install(far_notes=kind())
    server = _server()
    async with caller(server, home({"far-notes": {}})) as client:
        assert await _seen(client) == {
            "tools": {"far_notes_ping"},
            "resources": {"notes://far_notes/today"},
            "templates": {"notes://far_notes/day/{day}"},
            "prompts": {"far_notes_hello"},
        }
        assert (await client.call_tool("far_notes_ping")).data == "pong"
        for uri, text in {"notes://far_notes/day/monday": "monday", "notes://far_notes/today": "note"}.items():
            read = await client.read_resource(uri)
            assert [getattr(content, "text", None) for content in read] == [text]
        said = await client.get_prompt("far_notes_hello")
        assert [getattr(message.content, "text", None) for message in said.messages] == ["hello"]
    for other in (home({"fake": {}}), None):
        async with caller(server, other) as client:
            assert not any((await _seen(client)).values())
            assert (await client.call_tool_mcp("far_notes_ping", {})).is_error
            for uri in ("notes://far_notes/day/monday", "notes://far_notes/today"):
                with pytest.raises(Exception, match="(?i)not found|unknown"):
                    await client.read_resource(uri)
            with pytest.raises(Exception, match="(?i)not found|unknown"):
                await client.get_prompt("far_notes_hello")


@pytest.mark.feature("mcp-component-tags")
@pytest.mark.parametrize("kind", [Offers, Forwards])
async def test_what_a_connector_offers_carries_the_tag_of_the_connector(
    kind: type[Fake], home: Homes, install: Install
) -> None:
    install(far_notes=kind())
    async with caller(_server(), home({"far-notes": {}})) as client:
        offered = [
            *[tool for tool in await client.list_tools() if tool.name == "far_notes_ping"],
            *await client.list_resources(),
            *await client.list_resource_templates(),
            *await client.list_prompts(),
        ]
    assert [(found.meta or {})["fastmcp"]["tags"] for found in offered] == [["connector:far-notes"]] * 4


@pytest.mark.feature("connector-mounts")
async def test_a_connector_that_fails_to_offer_or_to_start_leaves_the_server_whole(
    home: Homes, install: Install
) -> None:
    from fastmcp.server.providers import Provider

    from scripts.mcp_serving import connectors

    class Late(Provider):
        def lifespan(self) -> Any:
            raise OSError("away")

    class Unstarted(Fake):
        def provider(self) -> Any:
            return Late()

    install(fails=Fails(), unstarted=Unstarted(), notes=Offers())
    root = home({"fails": {}, "unstarted": {}, "notes": {}})
    assert connectors.mount(Mock()) == ["project-rules", "unstarted", "notes"]
    async with caller(_server(), root) as client:
        assert (await _seen(client))["tools"] == {"notes_ping"}


@pytest.mark.feature("connector-mounts")
async def test_a_proxy_sends_no_header_of_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp.server import create_proxy

    from scripts.mcp_serving import connectors

    factory = Mock(wraps=create_proxy)
    monkeypatch.setattr("fastmcp.server.create_proxy", factory)
    connectors._proxy("http://127.0.0.1:1/mcp")
    client: Any = factory.call_args.args[0]
    assert client._transport_options.forward_incoming_headers is False


@pytest.mark.feature("connector-project-rules")
@pytest.mark.parametrize(("named", "switch"), [({"project-rules": {}}, ""), (None, "project-rules")])
async def test_the_project_rules_resource_lists_the_rule_files_of_the_callers_repository(
    named: dict[str, dict[str, int]] | None, switch: str, home: Homes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", switch)
    repo = tmp_path / "repo"
    (repo / ".claude" / "rules").mkdir(parents=True)
    for name in ("b.md", "a.md", "README.md"):
        (repo / ".claude" / "rules" / name).write_text(name)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    uri, sent = "project://rules", {_session.header("PWD"): str(repo)}
    server = _server()
    async with caller(server, home(named), sent=sent) as client:
        assert uri in (await _seen(client))["resources"]
        assert json.loads(await read_text(client, uri)) == {
            "root": str(repo),
            "rules": [".claude/rules/a.md", ".claude/rules/b.md"],
            "addresses": ["project://rules/a.md", "project://rules/b.md"],
        }
    async with caller(server, home(named)) as client:
        with pytest.raises(Exception, match="which folder the caller works in"):
            await client.read_resource(uri)
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "")
    async with caller(server, home({"fake": {}}), sent=sent) as client:
        assert uri not in (await _seen(client))["resources"]
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.read_resource(uri)


def _repository(root: Path, **rules: str) -> Path:
    (root / ".claude" / "rules").mkdir(parents=True)
    for name, text in rules.items():
        (root / ".claude" / "rules" / f"{name}.md").write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


@pytest.mark.feature("connector-project-rules")
@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
async def test_a_rule_file_is_read_at_its_address_and_no_tool_reads_it(
    target: str, home: Homes, tmp_path: Path
) -> None:
    from hooks.mcp import build_server

    repo = _repository(tmp_path / "repo", flow="ours\n")
    other = _repository(tmp_path / "other repo", flow="theirs\n", more="more\n")
    root = home({"project-rules": {}}, target=target)
    variable = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "copilot": "COPILOT_HOME"}[target]
    named = {"PWD": str(repo), _session.TARGET: target, variable: str(root)}
    sent = {_session.header(name): value for name, value in named.items()}
    server = build_server(["connectors", "doctrine", "disclosure"])
    async with caller(server, None, sent=sent) as client:
        assert not [tool.name for tool in await client.list_tools() if tool.name.startswith("project_rules")]
        templates = {found.uri_template: found.mime_type for found in await client.list_resource_templates()}
        assert templates["project://rules/{name}{?folder}"] == "text/markdown"
        assert templates["project://rules{?folder}"] == "application/json"
        assert await read_text(client, "project://rules/flow.md") == "ours\n"
        assert await text_of(client, "read_resource", uri="project://rules/flow.md") == "ours\n"
        for folder in (quote(str(other), safe=""), quote("../other repo")):
            listed = json.loads(await read_text(client, f"project://rules?folder={folder}"))
            assert listed["root"] == str(other)
            assert listed["rules"] == [".claude/rules/flow.md", ".claude/rules/more.md"]
            assert [await read_text(client, uri) for uri in listed["addresses"]] == ["theirs\n", "more\n"]
            assert await read_text(client, f"project://rules/flow.md?folder={folder}") == "theirs\n"


@pytest.mark.feature("connector-project-rules")
async def test_a_name_the_repository_does_not_hold_is_refused_with_the_names_it_holds(
    home: Homes, tmp_path: Path
) -> None:
    repo, root = _repository(tmp_path / "repo", a="a", b="b"), home({"project-rules": {}})
    bare = tmp_path / "bare"
    bare.mkdir()
    server = _server()
    async with caller(server, root, sent={_session.header("PWD"): str(repo)}) as client:
        for name in ("gone.md", "..%2F..%2Fsecret.md"):
            with pytest.raises(Exception, match=r"no rule .*; there are: a\.md, b\.md"):
                await client.read_resource(f"project://rules/{name}")
        with pytest.raises(Exception, match=r"no rule a\.md; there are: none"):
            await client.read_resource(f"project://rules/a.md?folder={quote(str(bare), safe='')}")
    async with caller(server, root) as client:
        with pytest.raises(Exception, match="which folder the caller works in"):
            await client.read_resource("project://rules/a.md")


def _nested(tmp_path: Path) -> tuple[Path, Path]:
    """A repository with a package that has rules of its own, and a folder deep inside that package."""
    repo = _repository(tmp_path / "repo", flow="root\n", top="top\n")
    rules = repo / "packages" / "hub" / ".claude" / "rules"
    rules.mkdir(parents=True)
    (rules / "flow.md").write_text("nearest\n")
    (rules / "own.md").write_text("own\n")
    (rules / "shared.md").symlink_to(repo / ".claude" / "rules" / "top.md")
    (tmp_path / "secret.md").write_text("private")
    (rules / "secret.md").symlink_to(tmp_path / "secret.md")
    deep = repo / "packages" / "hub" / "src" / "deep"
    deep.mkdir(parents=True)
    (repo / "packages" / "hub" / "src" / ".claude").mkdir()
    return repo, deep


@pytest.mark.feature("connector-project-rules")
@pytest.mark.parametrize("asked", ["the caller's own", "absolute", "relative"])
async def test_the_rules_folder_nearest_to_the_asked_folder_is_served_beside_the_root(
    asked: str, home: Homes, tmp_path: Path
) -> None:
    repo, deep = _nested(tmp_path)
    works_in, folder = {
        "the caller's own": (deep, ""),
        "absolute": (repo, str(deep)),
        "relative": (repo, "packages/hub/../hub/src/deep"),
    }[asked]
    query = f"?folder={quote(folder, safe='')}" if folder else ""
    sent = {_session.header("PWD"): str(works_in)}
    async with caller(_server(), home({"project-rules": {}}), sent=sent) as client:
        listed = json.loads(await read_text(client, f"project://rules{query}"))
        assert listed["root"] == str(repo)
        assert listed["rules"] == [
            "packages/hub/.claude/rules/flow.md",
            "packages/hub/.claude/rules/own.md",
            "packages/hub/.claude/rules/shared.md",
            ".claude/rules/top.md",
        ]
        texts = ["nearest\n", "own\n", "top\n", "top\n"]
        assert [await read_text(client, uri) for uri in listed["addresses"]] == texts
        assert await read_text(client, f"project://rules/own.md{query}") == "own\n"


@pytest.mark.feature("connector-project-rules")
async def test_a_nested_folder_serves_nothing_from_outside_the_repository(home: Homes, tmp_path: Path) -> None:
    repo, deep = _nested(tmp_path)
    (tmp_path / "outside").mkdir()
    (repo / "away").symlink_to(tmp_path / "outside")
    sent = {_session.header("PWD"): str(deep)}
    async with caller(_server(), home({"project-rules": {}}), sent=sent) as client:
        for name in ("gone.md", "secret.md", "..%2F..%2F..%2F..%2F..%2Fsecret.md"):
            with pytest.raises(Exception, match=r"no rule .*; there are: flow\.md, own\.md, shared\.md, top\.md"):
                await client.read_resource(f"project://rules/{name}")
        for folder in (repo, repo / "away"):
            listed = json.loads(await read_text(client, f"project://rules?folder={quote(str(folder), safe='')}"))
            assert listed["rules"] == [".claude/rules/flow.md", ".claude/rules/top.md"]


STARTED = """
import json, sys
from hooks.connectors import discovery
from tests.connectors.fakes import Fake

class Forwards(Fake):
    def proxy(self):
        return "http://127.0.0.1:1/mcp"

discovery.installed = lambda: {"far-notes": None}
discovery.load = lambda name: Forwards()
from hooks.mcp import build_server, tool_names
from scripts.mcp_serving import connectors

names = tool_names(build_server())
client = [name for name in sys.modules if name.startswith("fastmcp.client") or name.endswith("providers.proxy")]
print(json.dumps({"tools": names, "client": client, "mounted": connectors.mount(build_server([]))}))
"""


@pytest.mark.feature("mcp-server-lean-start")
def test_a_start_lists_every_tool_and_loads_no_proxy_client() -> None:
    root = Path(__file__).resolve().parents[2]
    inventory = json.loads((root / "tests" / "fixtures" / "mcp_inventory.json").read_text())
    env = {name: value for name, value in os.environ.items() if name not in ("ALLOWED_TOOLS", "MCP_CATEGORIES")}
    ran = subprocess.run(
        [sys.executable, "-c", STARTED], cwd=root, env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout.splitlines()[-1])
    assert {name for tools in inventory["tools"].values() for name in tools} <= set(said["tools"])
    assert said["mounted"] == ["far-notes"]
    assert said["client"] == []


@pytest.mark.feature("mcp-server-lean-start")
async def test_a_proxy_client_that_cannot_load_is_logged_by_name_and_takes_no_other_tool_away(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.mcp_serving import connectors

    made, log = Mock(side_effect=ImportError("no client")), Mock()
    monkeypatch.setattr(connectors, "_proxy", made)
    monkeypatch.setattr(connectors, "log", log)
    install(far_notes=Forwards(), notes=Offers())
    async with caller(_server(), home({"far-notes": {}, "notes": {}})) as client:
        made.assert_not_called()
        assert (await _seen(client))["tools"] == {"notes_ping"}
        refused = await client.call_tool_mcp("far_notes_ping", {})
        assert refused.is_error
        assert "far_notes_ping" in str(refused.content)
    made.assert_called_once()
    log.assert_called_once_with("connector proxy did not load", {"connector": "far-notes", "fault": "ImportError"})


@pytest.mark.feature("connector-tools")
async def test_the_status_names_what_is_installed_and_how_often_each_refreshes(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(fake=Fake(every=7), offers=Offers(every=9))
    async with caller(_server(), home({"fake": {}, "offers": {"every": 2, "max_bytes": 10}})) as client:
        said = await reply(client, "connector_status")
        refused = await reply(client, "connector_status", name="project-rules")
    assert said["installed"] == ["fake", "offers", "project-rules"]
    rows = said["connectors"]
    assert {name: (row["every"], row.get("facets")) for name, row in rows.items()} == {
        "fake": (7, []),
        "offers": (2, ["provider"]),
    }
    assert rows["fake"]["status"] == {"asked": 1}
    assert refused == {
        "success": False,
        "error": "your home names no connector 'project-rules'; it names: fake, offers",
    }


@pytest.mark.feature("connector-tools")
async def test_a_refresh_returns_the_text_and_names_the_failure(home: Homes, install: Install) -> None:
    def fail(_event: object) -> Any:
        raise RuntimeError("token=abc")

    install(fake=Fake(says={"refresh": [Block("now"), Block("too")]}), failing=Fake(does={"refresh": fail}))
    async with caller(_server(), home({"fake": {}, "failing": {}})) as client:
        said = await reply(client, "connector_refresh", name="fake", session_id="one")
        failed = await reply(client, "connector_refresh", name="failing", session_id="one")
        unknown = await reply(client, "connector_refresh", name="other", session_id="one")
        nobody = await reply(client, "connector_refresh", name="fake")
    assert nobody == {"success": False, "error": "no session id resolvable: pass session_id"}
    assert said == {"success": True, "text": "=== CONNECTOR: fake ===\nnow\n\n=== CONNECTOR: fake ===\ntoo"}
    assert failed == {"success": False, "error": "connector 'failing' failed: RuntimeError"}
    assert unknown["error"] == "your home names no connector 'other'"


@pytest.mark.feature("connector-tools")
async def test_a_caller_that_names_no_home_has_no_connector_whatever_the_server_runs_in(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(fake=Fake())
    monkeypatch.chdir(home({"fake": {}}))
    async with caller(_server(), None) as client:
        for tool in ("connector_status", "connector_refresh"):
            assert "names no connector 'fake'" in (await reply(client, tool, name="fake", session_id="one"))["error"]


@pytest.mark.feature("connector-tools")
def test_inside_its_own_process_the_caller_is_the_session_of_the_environment(
    home: Homes, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = home({}, target="codex")
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "one")
    monkeypatch.setenv("PWD", "/w")
    assert connectors.caller() == Caller(root, "one", "/w", "codex")
    assert connectors.caller("two", "/x") == Caller(root, "two", "/x", "codex")


@pytest.mark.feature("connector-tools")
async def test_the_two_brain_tools_are_agentibrain_aliases(home: Homes, install: Install) -> None:
    install(agentibrain=Fake(says={"refresh": [Block("feed")]}))
    server = _server()
    async with caller(server, home({"agentibrain": {}})) as client:
        direct = await reply(client, "connector_status", name="agentibrain")
        alias = await reply(client, "brain_status")
        assert alias["success"] is True
        assert alias["installed"] == direct["installed"]
        assert set(alias["connectors"]) == {"agentibrain"}
        assert await reply(client, "brain_refresh") == await reply(client, "connector_refresh", name="agentibrain")
    async with caller(server, home()) as client:
        assert await reply(client, "brain_status") == await reply(client, "connector_status", name="agentibrain")
        assert await reply(client, "brain_refresh") == await reply(client, "connector_refresh", name="agentibrain")


@pytest.mark.feature("connector-tools")
async def test_brain_aliases_reach_the_existing_overlay_name(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib.metadata import EntryPoint

    from hooks.connectors import discovery

    install(brain=Fake(says={"refresh": [Block("feed")]}))
    points = discovery.installed()
    alias = EntryPoint("agentibrain", points["brain"].value, discovery.GROUP)
    monkeypatch.setattr(discovery, "installed", lambda: {**points, "agentibrain": alias})
    server = _server()
    async with caller(server, home({"brain": {}})) as client:
        status = await reply(client, "brain_status")
        refreshed = await reply(client, "brain_refresh", session_id="one")
    assert status["success"] is True
    assert set(status["connectors"]) == {"brain"}
    assert (refreshed["success"], refreshed["text"].splitlines()) == (True, ["=== CONNECTOR: brain ===", "feed"])
    async with caller(server, home()) as client:
        assert (await reply(client, "brain_status"))["success"] is False


@pytest.mark.feature("connector-mounts")
@pytest.mark.parametrize("proxied", [False, True])
async def test_brain_feed_is_namespaced_and_hidden_without_the_overlay(
    proxied: bool, home: Homes, install: Install
) -> None:
    from fastmcp import FastMCP

    from scripts.mcp_serving import connectors as providers

    feed = FastMCP("brain-feed")

    @feed.resource("brain://feed")
    def read_feed() -> str:
        return "feed"

    class BrainFeed(Fake):
        def provider(self) -> object:
            return feed

    class BrainProxy(Fake):
        def proxy(self) -> providers.ProxySpec:
            return providers.ProxySpec(feed)

    connector = BrainProxy() if proxied else BrainFeed()
    pairs = providers.connector_providers({"agentibrain": connector})
    assert len(pairs) == 1
    assert pairs[0][1] == "agentibrain"
    install(agentibrain=connector)
    server = _server()
    async with caller(server, home({"agentibrain": {}})) as client:
        assert {str(resource.uri) for resource in await client.list_resources()} == {"brain://agentibrain/feed"}
        assert [
            getattr(content, "text", None) for content in await client.read_resource("brain://agentibrain/feed")
        ] == ["feed"]
    async with caller(server, home()) as client:
        assert await client.list_resources() == []
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.read_resource("brain://agentibrain/feed")
