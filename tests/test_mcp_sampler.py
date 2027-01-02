"""The optional brief of a doctrine search: hidden by default, bounded, and silent about what opens its gateway."""

import json
import re
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.mcp import _session
from tests.mcp_homes import caller, read_text, write_home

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


async def _brief(client: Any, q: str) -> dict[str, Any]:
    result = (await client.read_resource(f"doctrine://brief?q={q}"))[0]
    return json.loads(getattr(result, "text", ""))


@pytest.mark.feature("mcp-doctrine-brief")
async def test_without_a_sampler_the_refusal_names_the_setting() -> None:
    from fastmcp.exceptions import ToolError

    from scripts.mcp_serving.sampler import CallerSampler, NoSampler, complete, configured, lends, refusal

    assert configured({}) == NoSampler()
    assert refusal({}) == f"no model is configured: set {SETTING}"
    assert not lends({})
    with pytest.raises(ToolError) as refused:
        await complete({}, "system", "text", 20)
    assert str(refused.value) == refusal({})
    assert lends({SETTING: "borrow_caller_model"})
    assert not hasattr(NoSampler, "complete") and not hasattr(CallerSampler, "complete")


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
    from mcp.shared.exceptions import MCPError

    from scripts.mcp_serving.sampler import NoSampler, configured

    assert configured(settings) == NoSampler()
    server = _server(monkeypatch, settings)
    assert ("serves no brief" in capsys.readouterr().err) is bool(settings)
    async with caller(server, home) as client:
        templates = {item.uri_template for item in await client.list_resource_templates()}
        assert "doctrine://brief{?q}" not in templates
        with pytest.raises(MCPError):
            await client.read_resource("doctrine://brief?q=landing")


@pytest.mark.feature("mcp-doctrine-brief")
async def test_the_brief_of_the_gateway_holds_three_sections_in_four_hundred_characters(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.shared.exceptions import MCPError

    gateway = _gateway(monkeypatch, "word " * 200)
    server = _server(monkeypatch, GATEWAY)
    async with caller(server, home) as client:
        templates = {item.uri_template: item for item in await client.list_resource_templates()}
        brief_template = templates["doctrine://brief{?q}"]
        assert set((brief_template.meta or {})["fastmcp"]["tags"]) == {"doctrine", "sampling"}
        answer = await _brief(client, "landing")
        with pytest.raises(MCPError, match="no document matches zebra"):
            await _brief(client, "zebra")
    asked = gateway.asked[0]
    assert len(answer["brief"]) == 400
    assert answer["sources"] == ["rule/r0", "rule/r1", "rule/r2"]
    assert gateway.options["base_url"] == "https://models.example"
    assert gateway.options["api_key"] == PLANTED
    assert asked["model"] == "small" and asked["messages"][0]["content"].count("<section") == 3
    assert asked["max_tokens"] == 200 and "at most 400 characters" in asked["system"]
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
    from mcp.shared.exceptions import MCPError

    _gateway(monkeypatch, content)
    server = _server(monkeypatch, GATEWAY)
    async with caller(server, home) as client:
        if content is None or content == PLANTED:
            with pytest.raises(MCPError) as failure:
                await client.read_resource("doctrine://brief?q=landing")
            brief = str(failure.value)
        else:
            brief = await read_text(client, "doctrine://brief?q=landing")
        tools = str(await client.list_tools())
    assert PLANTED not in brief and PLANTED not in tools
    captured = capsys.readouterr()
    assert PLANTED not in captured.err + captured.out + caplog.text


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize(
    ("settings", "present"), [({}, False), ({SETTING: "borrow_caller_model"}, False), (GATEWAY, True)]
)
async def test_the_brief_resource_is_listed_for_the_gateway_kind_only(
    home: Path, monkeypatch: pytest.MonkeyPatch, settings: dict[str, str], present: bool
) -> None:
    from mcp.shared.exceptions import MCPError

    server = _server(monkeypatch, settings)
    async with caller(server, home) as client:
        templates = {item.uri_template for item in await client.list_resource_templates()}
        assert ("doctrine://brief{?q}" in templates) is present
        if not present:
            with pytest.raises(MCPError):
                await client.read_resource("doctrine://brief?q=landing")


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({}, f"no model is configured: set {SETTING}"),
        ({SETTING: "borrow_caller_model"}, "this client's own model writes the brief: get prompt brief"),
    ],
)
async def test_a_brief_address_no_gateway_serves_is_refused_with_its_reason(
    home: Path, monkeypatch: pytest.MonkeyPatch, settings: dict[str, str], reason: str
) -> None:
    from mcp.shared.exceptions import MCPError

    server = _server(monkeypatch, settings)
    async with caller(server, home) as client:
        with pytest.raises(MCPError, match=re.escape(reason)):
            await client.read_resource("doctrine://brief?q=landing")
        with pytest.raises(MCPError, match=re.escape(reason)):
            await client.read_resource("doctrine://brief?words=landing")


@pytest.mark.feature("mcp-doctrine-brief")
async def test_the_brief_prompt_answers_for_the_caller_kind_and_is_absent_otherwise(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.shared.exceptions import MCPError

    caller_server = _server(monkeypatch, {SETTING: "borrow_caller_model"})
    async with caller(caller_server, home) as client:
        assert "brief" in {prompt.name for prompt in await client.list_prompts()}
        filled = await client.get_prompt("brief", {"q": "landing"})
    text = getattr(filled.messages[0].content, "text", "")
    assert "at most 400 characters" in text and text.count("<section") == 3

    monkeypatch.delenv(SETTING, raising=False)
    no_sampler_server = _server(monkeypatch, {})
    async with caller(no_sampler_server, home) as client:
        assert "brief" not in {prompt.name for prompt in await client.list_prompts()}
        with pytest.raises(MCPError):
            await client.get_prompt("brief", {"q": "landing"})

    gateway_server = _server(monkeypatch, GATEWAY)
    async with caller(gateway_server, home) as client:
        assert "brief" not in {prompt.name for prompt in await client.list_prompts()}
        with pytest.raises(MCPError):
            await client.get_prompt("brief", {"q": "landing"})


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
        templates = {item.uri_template: item for item in await client.list_resource_templates()}
        meta = templates["doctrine://brief{?q}"].meta
        assert meta is not None
        assert "sampling" in meta["fastmcp"]["tags"]
        answer = await _brief(client, "landing")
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
        assert (await _brief(client, "landing"))["brief"] == "new settings brief"
    assert gateway.options["api_key"] == PLANTED
    for missing in ("AGENTIHOOKS_SAMPLING_BASE_URL", "AGENTIHOOKS_SAMPLING_API_KEY_ENV", NAMED):
        assert isinstance(configured({k: v for k, v in settings.items() if k != missing}), NoSampler)
    assert PLANTED not in capsys.readouterr().err
