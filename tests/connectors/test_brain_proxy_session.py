"""Whom the shared server serves the brain connector to: every caller whose home names it, but none refused a brain."""

import json
from typing import Any

import pytest

from hooks.connectors import brain
from hooks.context import profile_chain
from hooks.mcp import _peer, _session, build_server
from scripts.swarm import brain_binding
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake
from tests.mcp_homes import caller, text_of

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

OWN = {"brain_refresh", "brain_status"}
SEARCH, FEED = "brain_kb_search", "brain_brain_feed"
REFUSED = json.dumps({"status": brain_binding.REFUSED, "reason": "no swarm brain binding"})
BOUND = json.dumps({"status": brain_binding.BOUND, "mcp": "https://swarm-brain-mcp.example.test/mcp"})


class Forwards(Fake):
    def proxy(self) -> Any:
        from fastmcp import FastMCP

        remote = FastMCP("remote")
        remote.tool(lambda query: query, name="kb_search")
        remote.tool(lambda: "fed", name="brain_feed")
        remote.resource("notes://today", name="today")(lambda: "note")
        remote.prompt(lambda: "hello", name="hello")
        return remote


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What the calling process was started with, on a server that runs in a process of its own."""
    found: dict[str, str] = {}

    def environment(pid: int, names: tuple[str, ...]) -> dict[str, str]:
        return {name: found[name] for name in names if name in found and pid == 41}

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(_peer, "caller_pid", lambda: 41)
    monkeypatch.setattr(_peer, "environment", environment)
    monkeypatch.delenv("ALLOWED_TOOLS", raising=False)
    monkeypatch.delenv(brain_binding.VARIABLE, raising=False)
    return found


@pytest.fixture
def server(install: Install) -> Any:
    install(brain=Forwards(), notes=Forwards())
    return build_server(["connectors", "channels"])


async def _seen(client: Any) -> set[str]:
    """Every component of the two connectors the caller is shown."""
    named = [*await client.list_tools(), *await client.list_prompts()]
    names = {found.name for found in named if found.name.startswith(("brain_", "notes_"))}
    return (names | {str(found.uri) for found in await client.list_resources()}) - OWN


def _offered(name: str) -> set[str]:
    return {f"{name}_kb_search", f"{name}_brain_feed", f"{name}_hello", f"notes://{name}/today"}


@pytest.mark.feature("brain-proxy-session-parity")
@pytest.mark.parametrize("binding", ["", BOUND])
async def test_a_session_that_was_not_refused_sees_and_calls_every_brain_tool(
    server: Any, home: Homes, launched: dict[str, str], monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    """The refusal in the server's own environment is no word about its callers."""
    launched[brain_binding.VARIABLE] = binding
    monkeypatch.setenv(brain_binding.VARIABLE, REFUSED)
    async with caller(server, home({"brain": {}, "notes": {}})) as client:
        assert await _seen(client) == _offered("brain") | _offered("notes")
        assert await text_of(client, SEARCH, query="one") == "one"
        assert await text_of(client, FEED) == "fed"


@pytest.mark.feature("brain-proxy-session-parity")
async def test_a_refused_session_sees_and_calls_no_brain_tool_and_keeps_every_other(
    server: Any, home: Homes, launched: dict[str, str]
) -> None:
    launched[brain_binding.VARIABLE] = REFUSED
    async with caller(server, home({"brain": {}, "notes": {}})) as client:
        assert await _seen(client) == _offered("notes")
        assert OWN <= {tool.name for tool in await client.list_tools()}
        assert (await client.call_tool_mcp(SEARCH, {"query": "one"})).is_error
        assert await text_of(client, "notes_kb_search", query="one") == "one"
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.read_resource("notes://brain/today")


@pytest.mark.feature("brain-proxy-session-parity")
@pytest.mark.parametrize(
    ("rendered", "shown"), [(REFUSED, set[str]()), (BOUND, _offered("brain")), ("null", _offered("brain"))]
)
async def test_a_caller_whose_process_says_nothing_is_judged_by_the_launch_its_home_was_rendered_for(
    server: Any, home: Homes, launched: dict[str, str], rendered: str, shown: set[str]
) -> None:
    root = home({"brain": {}})
    (root / profile_chain.RENDER_STAMP).write_text(json.dumps({"swarm_brain": json.loads(rendered)}))
    async with caller(server, root) as client:
        assert await _seen(client) == shown
        launched[brain_binding.VARIABLE] = BOUND
        assert await _seen(client) == _offered("brain")


@pytest.mark.feature("brain-proxy-session-parity")
async def test_a_server_inside_the_refused_session_serves_it_no_brain_tool(
    server: Any, home: Homes, launched: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = home({"brain": {}})
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    async with caller(server, root) as client:
        assert await _seen(client) == _offered("brain")
        monkeypatch.setenv(brain_binding.VARIABLE, REFUSED)
        assert await _seen(client) == set()


@pytest.mark.feature("brain-proxy-session-parity")
async def test_the_brain_tools_the_server_has_of_its_own_are_told_apart(home: Homes, launched: dict[str, str]) -> None:
    async with caller(build_server(), home()) as client:
        own = {tool.name for tool in await client.list_tools() if tool.name.startswith("brain_")}
    assert own == OWN == brain.OWN
