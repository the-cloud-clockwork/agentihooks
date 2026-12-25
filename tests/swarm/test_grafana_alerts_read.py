import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from scripts import mcp_client
from scripts.swarm import grafana_alerts
from tests.mcp_doubles import gateway, gateway_headers

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

NOTE = {"id": 1, "newState": "Alerting", "text": "x {swarm=bottleneck}", "time": 1}


@pytest.fixture(autouse=True)
def endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_KEY_GATEWAY", "fixture")
    monkeypatch.setenv("LANGFUSE_MCP_URL", "http://fixture/mcp/")


def test_the_reader_asks_for_a_day_of_alert_state_history_through_the_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = gateway(monkeypatch, [json.dumps({"Payload": [NOTE]})])
    assert grafana_alerts.read_annotations(100_000_000, 0.5) == [NOTE]
    assert calls == [
        ("connect", "http://fixture/mcp/", gateway_headers("grafana")),
        ("connected",),
        ("call", "grafana-get_annotations", {"Type": "alert", "From": 100_000_000 - 86_400_000, "Limit": 1000}),
        ("closed",),
    ]


def test_the_reader_bounds_a_read_at_ten_seconds_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    call = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(mcp_client, "gateway_call", call)
    with pytest.raises(TimeoutError):
        grafana_alerts.read_annotations(100_000_000)
    assert call.await_args is not None
    assert call.await_args.args[-1] == 10


@pytest.mark.parametrize("body", [{"Payload": None}, {}, [NOTE], None])
def test_the_reader_takes_an_empty_or_odd_reply_as_no_history(monkeypatch: pytest.MonkeyPatch, body: Any) -> None:
    gateway(monkeypatch, [json.dumps(body)])
    assert grafana_alerts.read_annotations(100_000_000, 0.5) == []


def test_the_reader_gives_up_on_a_gateway_that_hangs_past_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = gateway(monkeypatch, [json.dumps({"Payload": [NOTE]})], connect_delay=2)
    with pytest.raises(TimeoutError):
        grafana_alerts.read_annotations(100_000_000, 0.05)
    assert ("connected",) not in calls


def test_the_reader_raises_on_a_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway(monkeypatch, [json.dumps({"Payload": [NOTE]})], error=True)
    with pytest.raises(RuntimeError, match="^Grafana annotations tool failed$"):
        grafana_alerts.read_annotations(100_000_000, 0.5)
