"""Every answer that recognises a ledger export, the router, the HTTP reply, the in process ledger answer and the
warm writer, takes the export paths of the api routes module, and those paths are the exports the API contract
names."""

import io
import re
import socket
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import warm_writer
from scripts.swarm_ledger.api import resources, routes
from scripts.swarm_ledger.api.errors import APIError
from scripts.swarm_ledger.repository import postgres
from scripts.tick.adapters import database_ledger

CONTRACT = Path(__file__).with_name("api_contract.md")
CONTRACT_EXPORTS = tuple(re.findall(r"POST `/([\w/]*export)`", CONTRACT.read_text()))
PLAIN = ("metadata", "tasks", "swarm/agents")
ANSWERS = ("router", "HTTP reply", "ledger answer", "ledger exchange", "warm writer", "warm writer with a query")
SERVICES: Any = SimpleNamespace()


def routed(path: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Whether the router sends a POST for ``path`` to the export answer."""
    sent: Any = object()
    monkeypatch.setattr(routes, "body", lambda handler, services: {})
    monkeypatch.setattr(routes, "export", lambda *args: sent)
    handler: Any = SimpleNamespace(command="POST")
    try:
        return routes.ledger_operation(handler, SERVICES, "s", path, "") is sent
    except APIError:
        return False


def bounds(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The replies the reply bound checks from now on."""
    checked: list[object] = []
    monkeypatch.setattr(resources, "bounded", checked.append)
    return checked


def http_unbounded(path: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Whether the HTTP reply to a request for ``path`` skips the reply bound."""
    checked = bounds(monkeypatch)
    monkeypatch.setattr(routes, "dispatch", lambda handler, services: {"data": {}})
    handler: Any = SimpleNamespace(path=f"/api/v1/ledgers/s/{path}", send=lambda *args: None)
    routes.handle(handler, SERVICES)
    return not checked


def ledger_unbounded(path: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Whether the in process ledger answer to a request for ``path`` skips the reply bound."""
    checked = bounds(monkeypatch)
    exchange = database_ledger.Exchange("POST", f"/api/v1/ledgers/s/{path}", Message(), io.BytesIO(b""))
    database_ledger.settled(exchange, path, lambda: {"data": {}})
    return not checked


def exchange_answers(reply: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the route code answer every in process exchange with ``reply``."""
    found = SimpleNamespace(policy=SimpleNamespace(allowed_hosts=("ledger",)))
    monkeypatch.setattr(database_ledger, "services", lambda: found)
    monkeypatch.setattr(database_ledger, "routes", SimpleNamespace(dispatch=lambda exchange, services: reply))


def exchange_unbounded(path: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    """Whether the in process exchange of a full API request for ``path`` skips the reply bound."""
    checked = bounds(monkeypatch)
    exchange_answers({"data": {}}, monkeypatch)
    database_ledger.exchanged("POST", f"/api/v1/ledgers/s/{path}", {}, {})
    return not checked


def watched(path: str) -> bool:
    """Whether the warm writer answers a request for ``path`` under the hang up watcher of an export."""
    caller, writer = socket.socketpair()
    with caller, writer, warm_writer.watched(writer, path):
        return postgres.EXPORT.get() is not None


def answered(path: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Whether each answer takes a request for ``path`` as an export."""
    return {
        "router": routed(path, monkeypatch),
        "HTTP reply": http_unbounded(path, monkeypatch),
        "ledger answer": ledger_unbounded(path, monkeypatch),
        "ledger exchange": exchange_unbounded(path, monkeypatch),
        "warm writer": watched(path),
        "warm writer with a query": watched(f"{path}?since=1"),
    }


@pytest.mark.feature("ledger-export-paths-agree")
@pytest.mark.parametrize("path", CONTRACT_EXPORTS)
def test_every_answer_takes_each_contract_export_as_an_export(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert answered(path, monkeypatch) == dict.fromkeys(ANSWERS, True)


@pytest.mark.feature("ledger-export-paths-agree")
@pytest.mark.parametrize("path", PLAIN)
def test_every_answer_takes_another_path_as_a_plain_request(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert answered(path, monkeypatch) == dict.fromkeys(ANSWERS, False)


@pytest.mark.feature("ledger-export-paths-agree")
@pytest.mark.parametrize("path", CONTRACT_EXPORTS)
def test_every_answer_reads_the_export_paths_constant(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "EXPORT_PATHS", tuple(kept for kept in routes.EXPORT_PATHS if kept != path))
    assert answered(path, monkeypatch) == dict.fromkeys(ANSWERS, False)


@pytest.mark.feature("ledger-export-paths-agree")
def test_the_export_paths_are_the_exports_the_api_contract_names() -> None:
    assert sorted(routes.EXPORT_PATHS) == sorted(CONTRACT_EXPORTS)


@pytest.mark.feature("ledger-export-paths-agree")
def test_a_swarm_export_above_the_reply_limit_passes_the_in_process_exchange(monkeypatch: pytest.MonkeyPatch) -> None:
    status = {"data": {"agents": "x" * resources.MAX_REPLY}}
    exchange_answers(status, monkeypatch)
    assert database_ledger.exchanged("POST", "/api/v1/ledgers/s/swarm/export", {}, {}) == status
