"""The doctrine read path: the agentihooks doctrine CLI and the doctrine MCP category over a disclosed home."""

import asyncio
import json
from pathlib import Path

import pytest

from hooks.mcp import _session
from scripts import cli_delegates
from scripts.doctrine import cli
from scripts.profiles import doctrine
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import TWO_ONE
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.test_profile_render import world as world

pytestmark = pytest.mark.xdist_group("mcp-sdk")


@pytest.fixture
def stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    for name in doctrine.HOMES:
        monkeypatch.delenv(name, raising=False)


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
def test_the_server_serves_the_doctrine_tools_from_their_category() -> None:
    from hooks.mcp import build_server
    from hooks.mcp.tools import CATEGORY_MODULES

    tools = {tool.name: tool for tool in asyncio.run(build_server(["doctrine"]).list_tools())}

    assert CATEGORY_MODULES["doctrine"] == "hooks.mcp.doctrine"
    assert set(tools) == {
        "doctrine_index",
        "doctrine_read",
        "doctrine_reload",
        "list_resources",
        "read_resource",
        "list_prompts",
        "get_prompt",
    }
    assert set(tools["doctrine_read"].parameters["properties"]) == {"id", "home", "format", "depth"}


@pytest.mark.feature("profile-disclosure-mcp")
def test_doctrine_read_takes_an_explicit_home_under_a_network_transport(
    disclosed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import doctrine as tools

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))

    result = json.loads(tools.doctrine_read("ci#2.1", str(disclosed)))
    assert set(result.pop("_meta")) == {"doctrine/etag", "doctrine/disclosure", "doctrine/version"}
    assert result == {
        "success": True,
        "home": str(disclosed),
        "id": "ci#2.1",
        "text": TWO_ONE,
    }
    refused = json.loads(tools.doctrine_read("ci#2.1"))
    assert refused == {"success": False, "error": tools.NETWORK}


@pytest.mark.feature("profile-disclosure-mcp")
def test_doctrine_index_falls_back_to_the_session_home_under_stdio(
    disclosed: Path, stdio: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import doctrine as tools

    assert json.loads(tools.doctrine_index())["success"] is False
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(disclosed))
    reply = json.loads(tools.doctrine_index())
    assert reply["success"] is True and "- rule/pkg-rule — A package rule" in reply["index"]


@pytest.mark.feature("profile-disclosure-mcp")
def test_a_tampered_index_cannot_redirect_a_read(disclosed: Path) -> None:
    from hooks.mcp import doctrine as tools

    path = disclosed / doctrine.DIR / doctrine.INDEX
    record = json.loads(path.read_text())
    row = next(item for item in record["docs"] if item["id"] == "rule/pkg-rule")
    row["file"] = "CLAUDE.md"
    path.write_text(json.dumps(record))
    reply = json.loads(tools.doctrine_read("rule/pkg-rule", str(disclosed)))
    assert reply == {"success": False, "error": "invalid doctrine file for rule/pkg-rule"}
