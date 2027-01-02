"""The doctrine read path: the agentihooks doctrine CLI and the doctrine resources over a disclosed home."""

import asyncio
import json
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _library, _session
from scripts import cli_delegates
from scripts.doctrine import cli
from scripts.profiles import doctrine
from tests.mcp_homes import caller, read_text
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import TWO_ONE
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.test_profile_render import world as world

pytestmark = pytest.mark.xdist_group("mcp-sdk")


@pytest.fixture(autouse=True)
def library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_library.LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(_library.LIBRARY, "_changed", set())
    monkeypatch.setattr(_library.LIBRARY, "_left", {})


@pytest.fixture
def stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    for name in doctrine.HOMES:
        monkeypatch.delenv(name, raising=False)


def _server() -> Any:
    from hooks.mcp import build_server

    return build_server(["doctrine", "disclosure"])


@pytest.mark.feature("profile-disclosure-cli")
def test_the_cli_delegates_doctrine_to_its_module() -> None:
    assert cli_delegates.DELEGATED_CLIS["doctrine"] == "scripts.doctrine.cli"
    assert cli_delegates.delegated_cli(["doctrine", "read"]) is cli.main


@pytest.mark.feature("profile-disclosure-cli")
def test_read_prints_a_cited_section_from_the_named_home(disclosed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["read", "CI Manifesto §2.1", "--home", str(disclosed)]) == 0
    assert capsys.readouterr().out == TWO_ONE


@pytest.mark.feature("profile-disclosure-cli")
def test_index_reads_this_sessions_home_by_default(
    disclosed: Path, stdio: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(disclosed))

    assert cli.main(["index"]) == 0
    assert "- ANTON-CORE-CI-MANIFESTO#2.1 — 2.1 Fast Lane" in capsys.readouterr().out


@pytest.mark.feature("profile-disclosure-cli")
def test_the_cli_refuses_without_a_home_and_an_unknown_id(
    disclosed: Path, stdio: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["index"]) == 1
    assert "no profile home with doctrine" in capsys.readouterr().err
    assert cli.main(["read", "rule/nope", "--home", str(disclosed)]) == 1
    assert "unknown doctrine id rule/nope" in capsys.readouterr().err


@pytest.mark.feature("profile-disclosure-mcp")
def test_the_doctrine_category_serves_the_reload_tool_and_the_four_standard_ones() -> None:
    from hooks.mcp import build_server
    from hooks.mcp.tools import CATEGORY_MODULES

    tools = {tool.name for tool in asyncio.run(build_server(["doctrine"]).list_tools())}

    assert CATEGORY_MODULES["doctrine"] == "hooks.mcp.doctrine"
    assert tools == {"doctrine_reload", "list_resources", "read_resource", "list_prompts", "get_prompt"}


@pytest.mark.feature("profile-disclosure-mcp")
async def test_a_section_is_read_from_the_home_the_request_names_under_a_network_transport(
    disclosed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.shared.exceptions import MCPError

    from hooks.mcp.doctrine import NETWORK

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    server = _server()

    async with caller(server, disclosed) as client:
        assert await read_text(client, "doctrine://docs/ci%232.1") == TWO_ONE
    async with caller(server, None) as client:
        with pytest.raises(MCPError, match=NETWORK):
            await read_text(client, "doctrine://docs/ci%232.1")
        with pytest.raises(MCPError, match=NETWORK):
            await read_text(client, "doctrine://index")


@pytest.mark.feature("profile-disclosure-mcp")
async def test_the_index_falls_back_to_the_session_home_under_stdio(
    disclosed: Path, stdio: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client
    from mcp.shared.exceptions import MCPError

    async with Client(_server()) as client:
        with pytest.raises(MCPError, match="this session's home keeps no doctrine"):
            await read_text(client, "doctrine://index")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
        listed = json.loads(await read_text(client, "doctrine://index"))["documents"]
    assert any("pkg-rule" in row["id"] for row in listed)


@pytest.mark.feature("profile-disclosure-mcp")
async def test_a_tampered_index_cannot_redirect_a_read(disclosed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.shared.exceptions import MCPError

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    path = disclosed / doctrine.DIR / doctrine.INDEX
    record = json.loads(path.read_text())
    row = next(item for item in record["docs"] if item["id"] == "rule/pkg-rule")
    row["file"] = "CLAUDE.md"
    path.write_text(json.dumps(record))
    async with caller(_server(), disclosed) as client:
        with pytest.raises(MCPError, match="invalid doctrine file for rule/pkg-rule"):
            await read_text(client, "doctrine://docs/rule/pkg-rule")
