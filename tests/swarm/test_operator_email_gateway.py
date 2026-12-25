import json

import pytest

from scripts.swarm import operator_email
from tests.mcp_doubles import gateway, gateway_headers

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


def test_gateway_send_calls_the_notifications_tool_once_with_the_session_key(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = {"status": "sent", "message_id": "m1"}
    calls = gateway(monkeypatch, [json.dumps(reply)])
    assert operator_email.gateway_send("https://gw/mcp/", "k", {"to": "a"}) == reply
    assert calls == [
        ("connect", "https://gw/mcp/", gateway_headers("notifications", "k")),
        ("connected",),
        ("call", "notifications-send_email", {"to": "a"}),
        ("closed",),
    ]


def test_gateway_send_raises_the_tool_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway(monkeypatch, ["refused: bad recipient"], error=True)
    with pytest.raises(RuntimeError, match="refused: bad recipient"):
        operator_email.gateway_send("https://gw/mcp/", "k", {})


def test_gateway_send_names_an_error_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway(monkeypatch, [], error=True)
    with pytest.raises(RuntimeError, match="^an error$"):
        operator_email.gateway_send("https://gw/mcp/", "k", {})


def test_gateway_send_reads_a_reply_without_text_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway(monkeypatch, [])
    assert operator_email.gateway_send("https://gw/mcp/", "k", {}) == {}


def test_gateway_send_raises_on_a_reply_that_is_not_an_object(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway(monkeypatch, ['["sent"]'])
    with pytest.raises(RuntimeError, match=r'a reply that is not an object: \["sent"\]'):
        operator_email.gateway_send("https://gw/mcp/", "k", {})


def test_gateway_send_is_bounded_by_its_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operator_email, "TIMEOUT_S", 0.05)
    gateway(monkeypatch, ["{}"], call_delay=0.5)
    with pytest.raises(TimeoutError):
        operator_email.gateway_send("https://gw/mcp/", "k", {})
