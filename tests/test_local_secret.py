"""The two local servers of a home that shares localhost with another one answer only a caller that sends its mark."""

import json
import sys
import threading
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from scripts import install, mcp_daemon, mcp_probe, serena_router_daemon
from scripts.profiles import certify, render
from scripts.targets import _common
from scripts.targets.codex_target import codex_mcp_entry
from scripts.targets.copilot_target import CopilotAdapter
from tests.test_mcp_export import _env, _exported
from tests.test_profile_render import world as world
from tests.test_serena_router import FAKE

if TYPE_CHECKING:
    import httpx2 as httpx

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

VARIABLE, HEADER = "AGENTIHOOKS_LOCAL_SECRET", "x-local-server-secret"
OURS = uuid.uuid4().hex
CALLERS = [({}, 403), ({HEADER: uuid.uuid4().hex}, 403), ({HEADER: OURS}, 200)]
NAMES = ["without", "with a wrong one", "with ours"]
OPEN = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
ACCEPT = {"Accept": "application/json, text/event-stream"}
ROUTER = "http://127.0.0.1:8643/mcp"
TARGETS = ["claude", "codex", "copilot"]


async def _answers(client: "httpx.AsyncClient", routes: dict[str, str]) -> list["httpx.Response"]:
    bodies: dict[str, Any] = {"/mcp": OPEN, "/release": {"path": "/nowhere"}}
    return [await client.request(method, path, json=bodies.get(path)) for path, method in routes.items()]


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize(("sent", "status"), CALLERS, ids=NAMES)
async def test_the_mcp_server_answers_only_a_caller_with_the_secret(
    tmp_path: Path, sent: dict[str, str], status: int
) -> None:
    import httpx2 as httpx

    routes = {"/mcp": "POST", mcp_daemon.STATE_PATH: "GET", mcp_daemon.RELOAD_PATH: "POST"}
    with certify.serving(_env(tmp_path) | {VARIABLE: OURS}, tmp_path / "server.log") as (port, _pid):
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base, headers=ACCEPT | sent, trust_env=False) as client:
            answers = await _answers(client, routes)
    assert [answer.status_code for answer in answers] == [status] * len(routes)
    assert OURS not in "".join(answer.text for answer in answers) + (tmp_path / "server.log").read_text()


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize(("sent", "status"), CALLERS, ids=NAMES)
async def test_the_serena_router_answers_only_a_caller_with_the_secret(sent: dict[str, str], status: int) -> None:
    import httpx2 as httpx

    from hooks.serena_router.app import build_app
    from hooks.serena_router.pool import BackendConfig, Pool

    app = build_app(Pool(BackendConfig(command=(sys.executable, str(FAKE)))), [], OURS)
    routes = {"/mcp": "POST", "/healthz": "GET", "/status.json": "GET", "/": "GET", "/release": "POST"}
    inside = httpx.ASGITransport(app=app)
    async with (
        app.state.session_manager.run(),
        httpx.AsyncClient(transport=inside, base_url="http://router", headers=ACCEPT | sent) as client,
    ):
        answers = await _answers(client, routes)
    assert [answer.status_code for answer in answers] == [status] * len(routes)
    assert OURS not in "".join(answer.text for answer in answers)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str | None]]:
    """A server on the port of both daemons that notes what each request sends in the header."""
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get(HEADER))
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"backends": [], "tools": []}).encode())

        do_POST = do_GET

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AGENTIHOOKS_MCP_SUPERVISOR", "pidfile")
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("MCP_PORT", str(server.server_port))
    monkeypatch.setenv("AGENTIHOOKS_SERENA_ROUTER_PORT", str(server.server_port))
    monkeypatch.setattr(mcp_daemon, "_already_running", lambda: True)
    yield seen
    server.shutdown()
    server.server_close()


CLIENTS: dict[str, Callable[[], object]] = {
    "state": lambda: mcp_daemon.serves_current("streamable-http", "/tool/python", "/"),
    "reload": mcp_daemon.reload,
    "probe": lambda: mcp_probe.probe(mcp_probe.Target("127.0.0.1", mcp_daemon.configured_port(), "/mcp", None), 1, 1),
    "router status": serena_router_daemon.status,
    "router release": lambda: serena_router_daemon.release("/nowhere"),
}


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize("client", list(CLIENTS))
@pytest.mark.parametrize("kept", [OURS, None], ids=["asked", "not asked"])
def test_the_command_line_sends_the_secret_its_home_keeps(
    asked: list[str | None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, client: str, kept: str | None
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    if kept:
        (tmp_path / "local-servers.env").write_text("=".join((VARIABLE, kept)) + "\n")
    CLIENTS[client]()
    assert asked == [kept]


def test_the_router_port_is_read_from_the_settings_files_of_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    assert serena_router_daemon.port() == 8643
    (tmp_path / "local-servers.env").write_text("AGENTIHOOKS_SERENA_ROUTER_PORT=8653\n")
    assert serena_router_daemon.port() == 8653


def _written(target: str, servers: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    if target == "claude":
        return {name: _common.sanitize_env_and_headers(name, spec, "file") for name, spec in servers.items()}
    if target == "copilot":
        return CopilotAdapter().mcp_entries(servers)
    entries = {name: codex_mcp_entry(name, spec)[0] for name, spec in servers.items()}
    return {name: entry for name, entry in entries.items() if entry is not None}


def _servers(target: str) -> dict[str, dict[str, Any]]:
    return {
        **install._build_mcp_config(target)["mcpServers"],
        "serena": {"type": "http", "url": f"{ROUTER}?tools=read_file"},
        "elsewhere": {"type": "http", "url": "https://tools.example/mcp", "headers": {"x-own": "1"}},
    }


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize("target", TARGETS)
def test_the_entries_of_a_home_with_a_secret_send_it_to_its_own_servers_alone(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(VARIABLE, OURS)
    monkeypatch.setenv("AGENTIHOOKS_SERENA_ROUTER_PORT", "8653")
    entries = _written(target, _servers(target))
    field = "env_http_headers" if target == "codex" else "headers"
    held = {"claude": f"${{{VARIABLE}}}", "codex": VARIABLE, "copilot": OURS}[target]
    assert entries["agentihooks"][field][HEADER] == held
    assert entries["serena"][field] == {HEADER: held}
    assert entries["serena"]["url"] == "http://127.0.0.1:8653/mcp?tools=read_file"
    assert HEADER not in json.dumps(entries["elsewhere"])
    assert (OURS in json.dumps(entries)) == (target == "copilot"), "only Copilot, which reads no reference, holds it"


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize("target", TARGETS)
def test_the_entries_of_a_home_without_a_secret_stay_as_they_were(target: str) -> None:
    entries = _written(target, _servers(target))
    assert HEADER not in json.dumps(entries)
    assert entries["serena"]["url"] == f"{ROUTER}?tools=read_file"
    assert not {"headers", "http_headers", "env_http_headers"} & set(entries["serena"])


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_the_exported_entry_prints_neither_the_secret_nor_its_name(tmp_path: Path) -> None:
    printed = json.dumps(_exported(_env(tmp_path) | {VARIABLE: OURS}))
    assert OURS not in printed
    assert VARIABLE not in printed


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_a_home_is_rendered_again_when_its_own_servers_change(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    stamps = [render.stamp("rb-role")]
    for name, value in ((VARIABLE, OURS), ("MCP_PORT", "8652"), ("AGENTIHOOKS_SERENA_ROUTER_PORT", "8653")):
        monkeypatch.setenv(name, value)
        stamps.append(render.stamp("rb-role"))
    assert all(stamps.count(stamp) == 1 for stamp in stamps)
    assert "local_servers" not in stamps[0]
    assert OURS not in json.dumps(stamps)
