"""The optional brief of a doctrine search: hidden by default, bounded, and silent about what opens its gateway."""

import io
import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _session
from tests.mcp_homes import caller, reply, text_of, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

PLANTED = "never-show-this"
NAMED = "PLANTED_VARIABLE"
SETTING = "AGENTIHOOKS_DOCTRINE_SAMPLER"
GATEWAY = {
    SETTING: "gateway",
    f"{SETTING}_URL": "https://models.example",
    f"{SETTING}_MODEL": "small",
    f"{SETTING}_KEY_VARIABLE": NAMED,
    NAMED: PLANTED,
}


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    for name in ("ALLOWED_TOOLS", *GATEWAY):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    docs = {f"rule/r{number}": f"worktree landing number {number}" for number in range(5)}
    return write_home(tmp_path / "home", docs)


def _server(monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]) -> Any:
    from hooks.mcp import build_server

    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    return build_server(["disclosure"])


@pytest.mark.feature("mcp-doctrine-brief")
async def test_without_a_sampler_the_refusal_names_the_setting() -> None:
    from fastmcp.exceptions import ToolError

    from scripts.mcp_serving.sampler import NoSampler, configured

    sampler = configured({})
    assert sampler == NoSampler()
    with pytest.raises(ToolError) as refused:
        await sampler.sample("system", "text")
    assert str(refused.value) == f"no model is configured: set {SETTING}"


class Gateway:
    """The model gateway: keeps what it was asked and answers with one text, or fails the way the network does."""

    def __init__(self, content: str | None) -> None:
        self.content = content
        self.asked: list[urllib.request.Request] = []

    def open(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        self.asked.append(request)
        if self.content is None:
            raise OSError(f"refused {request.headers} after {timeout}")
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": self.content}}]}).encode())


def _gateway(monkeypatch: pytest.MonkeyPatch, content: str | None) -> Gateway:
    from hooks.memory import embedding_process

    double = Gateway(content)
    monkeypatch.setattr(embedding_process, "no_redirect_opener", lambda: double)
    return double


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize(
    "settings",
    [
        {},
        {SETTING: "gateway"},
        {name: value for name, value in GATEWAY.items() if name != NAMED},
        {SETTING: "something-else"},
    ],
)
async def test_the_brief_is_hidden_and_refused_unless_a_sampler_is_configured(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], settings: dict[str, str]
) -> None:
    from scripts.mcp_serving.sampler import NoSampler, configured

    assert configured(settings) == NoSampler()
    server = _server(monkeypatch, settings)
    assert ("serves no brief" in capsys.readouterr().err) is bool(settings)
    async with caller(server, home) as client:
        assert "doctrine_brief" not in {tool.name for tool in await client.list_tools()}
        assert (await client.call_tool_mcp("doctrine_brief", {"words": "landing"})).is_error is True


@pytest.mark.feature("mcp-doctrine-brief")
async def test_the_brief_of_the_gateway_holds_three_sections_in_four_hundred_characters(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _gateway(monkeypatch, "word " * 200)
    server = _server(monkeypatch, GATEWAY)
    async with caller(server, home) as client:
        brief = next(tool for tool in await client.list_tools() if tool.name == "doctrine_brief")
        assert set((brief.meta or {})["fastmcp"]["tags"]) == {"doctrine", "sampling"}
        answer = await reply(client, "doctrine_brief", words="landing")
        nothing = await reply(client, "doctrine_brief", words="zebra")
    request = gateway.asked[0]
    assert isinstance(request.data, bytes)
    asked = json.loads(request.data)
    assert len(answer["brief"]) == 400
    assert answer["sources"] == ["rule/r0", "rule/r1", "rule/r2"]
    assert request.full_url == "https://models.example/chat/completions"
    assert request.get_header("Authorization") == f"Bearer {PLANTED}"
    assert asked["model"] == "small" and asked["messages"][1]["content"].count("<section") == 3
    assert nothing == {"success": False, "error": "no document matches zebra"}
    assert len(gateway.asked) == 1


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize("content", [None, "a brief"])
async def test_no_answer_of_the_server_holds_what_opens_the_gateway(
    home: Path, monkeypatch: pytest.MonkeyPatch, content: str | None
) -> None:
    _gateway(monkeypatch, content)
    server = _server(monkeypatch, GATEWAY)
    async with caller(server, home) as client:
        brief = await text_of(client, "doctrine_brief", words="landing")
        tools = str(await client.list_tools())
    assert PLANTED not in brief and PLANTED not in tools
    assert json.loads(brief)["success"] is (content is not None)


@pytest.mark.feature("mcp-doctrine-brief")
async def test_the_callers_model_is_borrowed_only_where_the_client_lends_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    server = _server(monkeypatch, {SETTING: "borrow_caller_model"})
    asked: list[str] = []

    async def lend(_messages: Any, params: Any, _context: Any) -> str:
        asked.append(params.system_prompt)
        return "from the caller"

    async with Client(server, sampling_handler=lend, mode="legacy") as client:
        lent = await reply(client, "doctrine_brief", words="landing")
    async with Client(server, mode="legacy") as client:
        without = await reply(client, "doctrine_brief", words="landing")
    async with Client(server, sampling_handler=lend) as client:
        modern = await reply(client, "doctrine_brief", words="landing")
    assert lent["brief"] == "from the caller"
    assert len(asked) == 1 and "at most 400 characters" in asked[0]
    for refused in (without, modern):
        assert refused["success"] is False and "lends no model" in refused["error"]
