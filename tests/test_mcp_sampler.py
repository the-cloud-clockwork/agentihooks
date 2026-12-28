"""The optional brief of a doctrine search: hidden by default, bounded, and silent about what opens its gateway."""

import json
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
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
    for name in (
        "ALLOWED_TOOLS",
        *GATEWAY,
        "AGENTIHOOKS_SAMPLING_BASE_URL",
        "AGENTIHOOKS_SAMPLING_API_KEY_ENV",
        "AGENTIHOOKS_SAMPLING_MODEL",
    ):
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
        await sampler.complete("system", "text", 20)
    assert str(refused.value) == f"no model is configured: set {SETTING}"


class Gateway:
    def __init__(self, content: str | None) -> None:
        self.content = content
        self.asked: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}
        self.messages = self

    def open(self, request: urllib.request.Request, timeout: float) -> None:
        raise OSError("the old gateway protocol is refused")

    async def __aenter__(self) -> "Gateway":
        return self

    async def __aexit__(self, *args: object) -> None:
        pass

    async def create(self, **kwargs: Any) -> Any:
        self.asked.append(kwargs)
        if self.content is None:
            raise OSError(f"refused {self.options}")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.content)])


def _gateway(monkeypatch: pytest.MonkeyPatch, content: str | None) -> Gateway:
    from hooks.memory import embedding_process

    double = Gateway(content)

    def sdk(**kwargs: Any) -> Gateway:
        double.options = kwargs
        return double

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(AsyncAnthropic=sdk))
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
    asked = gateway.asked[0]
    assert len(answer["brief"]) == 400
    assert answer["sources"] == ["rule/r0", "rule/r1", "rule/r2"]
    assert gateway.options["base_url"] == "https://models.example"
    assert gateway.options["api_key"] == PLANTED
    assert asked["model"] == "small" and asked["messages"][0]["content"].count("<section") == 3
    assert asked["max_tokens"] == 200 and "at most 400 characters" in asked["system"]
    assert nothing == {"success": False, "error": "no document matches zebra"}
    assert len(gateway.asked) == 1


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize("content", [None, "a brief", PLANTED])
async def test_no_answer_of_the_server_holds_what_opens_the_gateway(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str | None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _gateway(monkeypatch, content)
    server = _server(monkeypatch, GATEWAY)
    async with caller(server, home) as client:
        brief = await text_of(client, "doctrine_brief", words="landing")
        tools = str(await client.list_tools())
    assert PLANTED not in brief and PLANTED not in tools
    captured = capsys.readouterr()
    assert PLANTED not in captured.err + captured.out + caplog.text
    assert json.loads(brief)["success"] is (content is not None and content != PLANTED)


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
    assert modern["brief"] == "from the caller"
    assert len(asked) == 1 and "at most 400 characters" in asked[0]
    for refused in (lent, without):
        assert refused["success"] is False and "lends no model" in refused["error"]


@pytest.mark.feature("mcp-doctrine-brief")
async def test_modern_sampling_returns_a_request_and_consumes_only_its_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client
    from mcp.shared.exceptions import MCPError
    from mcp.types import CallToolResult, CreateMessageRequest, CreateMessageResult, InputRequiredResult, TextContent

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    server = _server(monkeypatch, {SETTING: "borrow_caller_model"})

    async def lend(_messages: Any, _params: Any, _context: Any) -> str:
        raise AssertionError("raw call must return its sampling request")

    async with Client(server, sampling_handler=lend) as client:
        first = await client.session.call_tool("doctrine_brief", {"words": "landing"}, allow_input_required=True)
        assert isinstance(first, InputRequiredResult)
        assert first.input_requests and first.request_state
        key, request = next(iter(first.input_requests.items()))
        assert isinstance(request, CreateMessageRequest)
        assert request.params.max_tokens == 200 and request.params.system_prompt
        assert isinstance(request.params.messages[0].content, TextContent)
        answer = CreateMessageResult(
            role="assistant", model="caller", content=TextContent(type="text", text="borrowed")
        )
        resumed = await client.session.call_tool(
            "doctrine_brief",
            {"words": "landing"},
            input_responses={key: answer},
            request_state=first.request_state,
            allow_input_required=True,
        )
        assert isinstance(resumed, CallToolResult)
        content = resumed.content[0]
        assert isinstance(content, TextContent)
        assert json.loads(content.text)["brief"] == "borrowed"
        with pytest.raises(MCPError, match="Invalid or expired requestState"):
            await client.session.call_tool(
                "doctrine_brief",
                {"words": "worktree"},
                input_responses={key: answer},
                request_state=first.request_state,
                allow_input_required=True,
            )
    async with Client(server) as client:
        refused = await reply(client, "doctrine_brief", words="landing")
        assert refused["success"] is False


@pytest.mark.feature("mcp-doctrine-brief")
async def test_complete_sampler_query_and_sampling_tag(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving import sampler

    calls: list[tuple[str, str, int]] = []

    class Fake:
        async def complete(self, system: str, prompt: str, max_tokens: int) -> str:
            calls.append((system, prompt, max_tokens))
            return "a fake brief"

    monkeypatch.setattr(sampler, "configured", lambda _env: Fake())
    server = _server(monkeypatch, {})
    async with caller(server, home) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        meta = tools["doctrine_brief"].meta
        assert meta is not None
        assert "sampling" in meta["fastmcp"]["tags"]
        answer = await reply(client, "doctrine_brief", query="landing")
    assert answer["brief"] == "a fake brief"
    assert len(calls) == 1 and calls[0][2] == 200 and calls[0][1].count("<section") == 3


@pytest.mark.feature("mcp-doctrine-brief")
async def test_sampling_settings_use_the_named_environment_key(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.mcp_serving.sampler import GatewaySampler, NoSampler, configured

    settings = {
        "AGENTIHOOKS_SAMPLING_BASE_URL": "https://models.example",
        "AGENTIHOOKS_SAMPLING_API_KEY_ENV": NAMED,
        "AGENTIHOOKS_SAMPLING_MODEL": "small",
        NAMED: PLANTED,
    }
    assert isinstance(configured({}), NoSampler)
    assert isinstance(configured(settings), GatewaySampler)
    gateway = _gateway(monkeypatch, "new settings brief")
    server = _server(monkeypatch, settings)
    async with caller(server, home) as client:
        assert (await reply(client, "doctrine_brief", query="landing"))["brief"] == "new settings brief"
    assert gateway.options["api_key"] == PLANTED
    for missing in ("AGENTIHOOKS_SAMPLING_BASE_URL", "AGENTIHOOKS_SAMPLING_API_KEY_ENV", NAMED):
        assert isinstance(configured({k: v for k, v in settings.items() if k != missing}), NoSampler)
    assert PLANTED not in capsys.readouterr().err
