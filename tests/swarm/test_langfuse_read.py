import asyncio
import json

import httpx2
import pytest

from scripts import mcp_client
from scripts.swarm.langfuse_read import read_summary
from tests.mcp_doubles import gateway, gateway_headers

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.parametrize("outcome", ["success", "error", "timeout"])
def test_reader_uses_the_named_project_window_and_bounded_transport(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    window = {"fromTimestamp": "2026-10-11T18:00:00Z", "toTimestamp": "2026-10-11T19:00:00Z"}
    payload = {"swarm": "rig-grade-swarm", "window": window, "agents": []}
    calls = gateway(
        monkeypatch,
        [json.dumps(payload)],
        error=outcome == "error",
        call_delay=0.5 if outcome == "timeout" else 0.0,
    )
    monkeypatch.setenv("MCP_KEY_GATEWAY", "fixture")
    monkeypatch.setenv("LANGFUSE_MCP_URL", "http://fixture/mcp/")
    if outcome == "success":
        assert read_summary("rig-grade-swarm", window, 0.05) == payload
    else:
        with pytest.raises(RuntimeError if outcome == "error" else TimeoutError) as error:
            read_summary("rig-grade-swarm", window, 0.05)
        if outcome == "error":
            assert str(error.value) == "Langfuse summary tool failed"
    assert calls == [
        ("connect", "http://fixture/mcp/", gateway_headers("langfuse_tools")),
        ("connected",),
        (
            "call",
            "langfuse_tools-swarm_error_latency_summary",
            {
                "swarm": "rig-grade-swarm",
                "project": "agent-swarm",
                "from_timestamp": window["fromTimestamp"],
                "to_timestamp": window["toTimestamp"],
            },
        ),
        ("closed",),
    ]


def test_gateway_client_names_the_host_header_for_tls_on_an_encrypted_address() -> None:
    async def prepared() -> httpx2.Request:
        async with mcp_client.gateway_client(headers={"Host": "llm.homeofanton.com"}) as client:
            request = client.build_request("POST", "https://10.10.30.200/toolset/swarm-controller/mcp")
            for hook in client.event_hooks["request"]:
                await hook(request)
            return request

    request = asyncio.run(prepared())
    assert request.url.scheme == "https"
    assert request.url.host == "10.10.30.200"
    assert request.headers["Host"] == "llm.homeofanton.com"
    assert request.extensions["sni_hostname"] == "llm.homeofanton.com"


def test_reader_requires_the_configured_endpoint_before_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = gateway(monkeypatch, [])
    monkeypatch.setenv("MCP_KEY_GATEWAY", "fixture")
    monkeypatch.delenv("LANGFUSE_MCP_URL", raising=False)
    with pytest.raises(KeyError) as error:
        read_summary("rig-grade-swarm", {}, 0.05)
    assert error.value.args == ("LANGFUSE_MCP_URL",)
    assert calls == []
