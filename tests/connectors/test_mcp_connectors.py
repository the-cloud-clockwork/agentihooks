"""Connectors on the shared server: their tools and content under their own name, and the two generic tools."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.connectors.contract import Block
from hooks.connectors.host import Caller
from hooks.mcp import _session, connectors
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake
from tests.mcp_homes import caller, reply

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
async def test_a_proxy_sends_no_header_of_the_caller() -> None:
    from scripts.mcp_serving import connectors

    client: Any = connectors._proxy("http://127.0.0.1:1/mcp").client_factory()
    assert client._transport_options.forward_incoming_headers is False


@pytest.mark.feature("connector-tools")
async def test_the_status_names_what_is_installed_and_how_often_each_refreshes(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hooks.context.brain_adapter.get_status", Mock(return_value={"enabled": False}))
    install(fake=Fake(every=7), offers=Offers(every=9))
    async with caller(_server(), home({"fake": {}, "offers": {"every": 2, "max_bytes": 10}})) as client:
        said = await reply(client, "connector_status")
        refused = await reply(client, "connector_status", name="project-rules")
    assert said["installed"] == ["fake", "offers", "project-rules"]
    rows = said["connectors"]
    assert {name: (row["every"], row.get("facets")) for name, row in rows.items()} == {
        "fake": (7, []),
        "offers": (2, ["provider"]),
        "brain": (20, None),
    }
    assert rows["fake"]["status"] == {"asked": 1}
    assert (rows["brain"]["served_by"], rows["brain"]["status"]) == ("adapter", {"enabled": False})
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
    assert said == {"success": True, "published": 0, "text": "now\n\ntoo"}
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
async def test_the_two_brain_tools_ask_the_adapter_until_a_brain_connector_serves_the_caller(
    home: Homes, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, refresh = Mock(return_value={"enabled": True}), Mock(return_value=True)
    monkeypatch.setattr("hooks.context.brain_adapter.get_status", status)
    monkeypatch.setattr("hooks.context.brain_adapter.force_refresh", refresh)
    install(brain=Fake(says={"refresh": [Block("feed")]}))
    server = _server()
    async with caller(server, home()) as client:
        assert await reply(client, "brain_status") == {"success": True, "enabled": True}
        assert await reply(client, "brain_refresh") == {"success": True, "published": True}
        assert (await reply(client, "connector_refresh", name="brain"))["published"] == 1
    assert (status.call_count, refresh.call_count) == (1, 2)
    async with caller(server, home({"brain": {}})) as client:
        assert (await reply(client, "brain_status"))["status"] == {"asked": 1}
        assert await reply(client, "brain_refresh") == {"success": True, "published": True}
    assert (status.call_count, refresh.call_count) == (1, 2)
