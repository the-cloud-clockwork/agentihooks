"""The shared agentihooks MCP server over real HTTP: its inventory, whose call it is, and what a caller may change."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from scripts.profiles import doctrine

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = json.loads((ROOT / "tests" / "fixtures" / "mcp_inventory.json").read_text())
SCHEMA_KEYS = ("type", "default", "anyOf", "items", "enum")
HOME = "x-agentihooks-claude-config-dir"


def _home(path: Path, text: str) -> Path:
    """A profile home whose doctrine holds one rule with this text."""
    file = f"{doctrine.DIR}/docs/000.md"
    (path / file).parent.mkdir(parents=True)
    (path / file).write_text(text)
    row = {"id": "rule/one", "group": "rules", "description": text, "place": "demand", "file": file}
    (path / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"home": str(path), "aliases": {}, "docs": [row]}))
    return path


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def state(tmp_path: Path) -> Path:
    path = tmp_path / "state"
    path.mkdir()
    return path


@pytest.fixture
def loaded_file(tmp_path: Path) -> Path:
    path = tmp_path / "hooks" / "linked_probe.py"
    path.parent.mkdir()
    path.write_text("VALUE = 1\n")
    return path


@pytest.fixture
def url(tmp_path: Path, state: Path, loaded_file: Path) -> Iterator[str]:
    """A server process started from a shell that itself carries a master's identity and a profile home."""
    port = _free_port()
    env = {name: value for name, value in os.environ.items() if name not in ("ALLOWED_TOOLS", "MCP_CATEGORIES")}
    env |= {
        "MCP_TRANSPORT": "streamable-http",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
        "AGENTIHOOKS_HOME": str(state),
        "BROADCAST_FILE": str(state / "broadcast.json"),
        "AGENTIHOOKS_AGENT_NAME": "shell@demo",
        "AGENTIHOOKS_SWARM": "demo",
        "AGENTIHOOKS_SWARM_TASK": "master",
        "CLAUDE_CONFIG_DIR": str(_home(tmp_path / "daemon", "the daemon's own")),
        "CLAUDE_CODE_SESSION_ID": "daemon-shell",
    }
    log = tmp_path / "server.log"
    startup = (
        "import importlib.util, runpy, sys; from pathlib import Path; "
        "from hooks.mcp import _current; "
        "path = Path(sys.argv[1]); "
        "spec = importlib.util.spec_from_file_location('hooks.linked_probe', path); "
        "module = importlib.util.module_from_spec(spec); "
        "sys.modules[spec.name] = module; spec.loader.exec_module(module); "
        "_current.remember(path.parent.parent); "
        "runpy.run_module('hooks.mcp', run_name='__main__')"
    )
    with log.open("wb") as out:
        server = subprocess.Popen(
            [sys.executable, "-c", startup, str(loaded_file)], cwd=ROOT, env=env, stdout=out, stderr=out
        )
    try:
        deadline = time.monotonic() + 60
        while True:
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            assert server.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.terminate()
        server.wait(timeout=15)


async def _call(url: str, tool: str, arguments: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from scripts import mcp_client

    async with Client(StreamableHttpTransport(url, headers=headers or {})) as client:
        return json.loads(mcp_client.texts(await client.call_tool_mcp(tool, arguments))[0])


async def _read(url: str, uri: str, headers: dict[str, str] | None = None) -> Any:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    async with Client(StreamableHttpTransport(url, headers=headers or {})) as client:
        return (await client.read_resource(uri))[0]


_CALL_AS = (
    "import asyncio, json, sys\n"
    "from fastmcp import Client\n"
    "from fastmcp.client.transports import StreamableHttpTransport\n"
    "from scripts import mcp_client\n"
    "async def go():\n"
    "    async with Client(StreamableHttpTransport(sys.argv[1], headers=json.loads(sys.argv[4]))) as client:\n"
    "        reply = await client.call_tool_mcp(sys.argv[2], json.loads(sys.argv[3]))\n"
    "        print(mcp_client.texts(reply)[0])\n"
    "asyncio.run(go())\n"
)


def _call_as(
    url: str, env: dict[str, str], tool: str, arguments: dict[str, Any], headers: dict[str, str] | None = None
) -> Any:
    """Call *tool* on the running server from a fresh subprocess started with exactly *env*, so the server's own
    caller identification reads this subprocess's real, baked-in environment through /proc, not a patched one."""
    out = subprocess.run(
        [sys.executable, "-c", _CALL_AS, url, tool, json.dumps(arguments), json.dumps(headers or {})],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip())


def _schema(schema: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    properties = {
        name: {key: value for key, value in prop.items() if key in SCHEMA_KEYS}
        for name, prop in schema.get("properties", {}).items()
    }
    return properties, sorted(schema.get("required", []))


@pytest.mark.feature("mcp-http-tool-parity")
async def test_the_server_keeps_every_tool_template_and_prompt_of_the_frozen_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp import Client

    from hooks.mcp import build_server

    for name in ("ALLOWED_TOOLS", "AGENTIHOOKS_SESSION_CATALOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    for category, tools in INVENTORY["tools"].items():
        async with Client(build_server([category])) as client:
            listed = {tool.name: tool for tool in await client.list_tools()}
        assert set(listed) == set(tools) | {"list_resources", "read_resource", "list_prompts", "get_prompt"}, category
        for name, frozen in tools.items():
            assert _schema(listed[name].input_schema) == (frozen["properties"], frozen["required"]), name
            assert " ".join((listed[name].description or "").split()).startswith(frozen["summary"]), name
            assert listed[name].output_schema is None, name
    async with Client(build_server()) as client:
        templates = {str(item.uri_template): item for item in await client.list_resource_templates()}
        prompts = {item.name: sorted(arg.name for arg in item.arguments or []) for item in await client.list_prompts()}
    assert {uri: {"name": item.name, "mime_type": item.mime_type} for uri, item in templates.items()} == INVENTORY[
        "resource_templates"
    ]
    assert prompts == INVENTORY["prompts"]


@pytest.mark.feature("mcp-http-caller-identity")
async def test_two_callers_on_one_server_read_their_own_homes(url: str, tmp_path: Path) -> None:
    homes = [_home(tmp_path / name, f"home of {name}") for name in ("first", "second")]
    replies = await asyncio.gather(*(_read(url, "doctrine://docs/rule/one", {HOME: str(home)}) for home in homes * 3))
    assert [reply.text for reply in replies] == [f"home of {home.name}" for home in homes * 3]


@pytest.mark.feature("mcp-http-caller-identity")
async def test_a_harness_is_answered_from_its_own_home_and_never_from_one_it_inherited(
    url: str, tmp_path: Path
) -> None:
    from mcp.shared.exceptions import MCPError

    headers = {"claude": HOME, "codex": "x-agentihooks-codex-home", "copilot": "x-agentihooks-copilot-home"}
    homes = {target: str(_home(tmp_path / target, f"home of {target}")) for target in headers}
    every = {headers[target]: home for target, home in homes.items()}

    async def read(sent: dict[str, str]) -> Any:
        return await _read(url, "doctrine://docs/rule/one", sent)

    for target, home in homes.items():
        assert (await read({**every, "x-agentihooks-target": target})).text == f"home of {target}"
    for target in ("codex", "copilot"):
        with pytest.raises(MCPError):
            await read({HOME: homes["claude"], "x-agentihooks-target": target})


@pytest.mark.feature("mcp-http-caller-identity")
@pytest.mark.parametrize("headers", [{}, {HOME: "${CLAUDE_CONFIG_DIR:-}"}, {HOME: ""}])
async def test_a_call_without_identity_is_refused_and_never_answered_from_the_servers_shell(
    url: str, headers: dict[str, str]
) -> None:
    import re

    from mcp.shared.exceptions import MCPError

    from hooks.mcp.doctrine import NETWORK as NO_HOME
    from hooks.mcp.plans import NETWORK as NO_AUTHOR

    with pytest.raises(MCPError, match=re.escape(NO_HOME)):
        await _read(url, "doctrine://index", headers)
    assert await _call(url, "plan_ingest", {"ledger": "demo", "text": "# Plan"}, headers) == {
        "success": False,
        "error": NO_AUTHOR,
    }


@pytest.mark.feature("mcp-server-one-code-state")
async def test_a_call_is_answered_while_a_loaded_file_gets_and_loses_a_hard_link(
    url: str, loaded_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = os.link

    def mounted_link(source: Path, destination: Path) -> None:
        if source.is_relative_to(ROOT):
            raise OSError(18, "Invalid cross-device link")
        link(source, destination)

    monkeypatch.setattr(os, "link", mounted_link)
    import re

    from mcp.shared.exceptions import MCPError

    from hooks.mcp.doctrine import NETWORK as NO_HOME

    async def refused() -> None:
        with pytest.raises(MCPError, match=re.escape(NO_HOME)):
            await _read(url, "doctrine://index", {})

    await refused()
    with TemporaryDirectory(prefix="mcp-linked-", dir=loaded_file.parent) as folder:
        os.link(loaded_file, Path(folder) / "linked.py")
        assert loaded_file.stat().st_nlink == 2
        await refused()
    assert loaded_file.stat().st_nlink == 1
    await refused()


CONDITION = {"step": "pre", "matcher": "webfetch", "name": "note", "script": "exit 0", "scope": "directory"}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


_SWARM_IDENTITY = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_LANE", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_QUICK_SWARM")


@pytest.mark.feature("mcp-http-condition-authorization")
def test_an_unbound_caller_sets_and_clears_a_condition_through_the_real_server(url: str, repo: Path) -> None:
    env = {name: value for name, value in os.environ.items() if name not in _SWARM_IDENTITY}
    created = _call_as(url, env, "condition_set", {**CONDITION, "cwd": str(repo)})
    assert created["success"] is True, created
    cleared = _call_as(url, env, "condition_clear", {"file": Path(created["path"]).name, "cwd": str(repo)})
    assert cleared["success"] is True, cleared
    assert not Path(created["path"]).exists()


@pytest.mark.feature("mcp-http-condition-authorization")
def test_an_engineer_lane_is_refused_through_the_real_server(url: str, repo: Path) -> None:
    from hooks.context import conditions

    env = {**os.environ, "AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_LANE": "eng", "AGENTIHOOKS_SWARM_TASK": "t1"}
    reply = _call_as(url, env, "condition_set", {**CONDITION, "cwd": str(repo)})
    assert reply == {"success": False, "error": conditions.MASTER_ONLY.format(slug="rig")}
    assert not (repo / ".agentihooks").exists()


@pytest.mark.feature("mcp-http-condition-authorization")
def test_a_forged_master_header_does_not_excuse_a_worker_lane(url: str, repo: Path) -> None:
    from hooks.context import conditions

    env = {**os.environ, "AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_SWARM_LANE": "eng", "AGENTIHOOKS_SWARM_TASK": "t1"}
    forged = {"x-agentihooks-swarm": "", "x-agentihooks-swarm-lane": "", "x-agentihooks-agent-name": "master"}
    reply = _call_as(url, env, "condition_set", {**CONDITION, "cwd": str(repo)}, forged)
    assert reply == {"success": False, "error": conditions.MASTER_ONLY.format(slug="demo")}
    assert not (repo / ".agentihooks").exists()


@pytest.mark.feature("mcp-http-condition-authorization")
async def test_a_process_that_holds_a_master_seat_writes_a_condition(url: str, repo: Path, state: Path) -> None:
    (state / "active-sessions.json").write_text(json.dumps({"seated": {"pid": os.getpid(), "status": "alive"}}))
    seats = state / "master_seats"
    seats.mkdir()
    (seats / "seated.json").write_text(json.dumps({"slug": "demo", "name": "master@1"}))
    reply = await _call(url, "condition_set", {**CONDITION, "cwd": str(repo)})
    assert reply["success"] is True, reply
    assert Path(reply["path"]).is_relative_to(repo)
