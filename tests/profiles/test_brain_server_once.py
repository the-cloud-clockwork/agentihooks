"""A home that takes the brain through the shared server lists one brain server; every other home lists today's."""

import json
import os
import socket
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import tool_deps
from scripts.profiles import brain_server
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

ROOT = Path(__file__).resolve().parents[2]
PLACE = "https://swarm-brain-mcp.example.test/mcp"
DIRECT = {"type": "http", "url": "https://brain.example.test/mcp", "headers": {"X-API-Key": "${BRAIN_TEST_KEY}"}}
CONNECTOR = """
import os
import sys

from fastmcp import FastMCP

from hooks.mcp import _current

sys.modules["scripts.fake_brain"] = sys.modules[__name__]
_current.STARTED = float("inf")


class Brain:
    every = 20

    def start(self, event):
        return []

    prompt = refresh = start

    def compact(self, event):
        return None

    def status(self, event):
        return {"mcp": os.environ["FAKE_BRAIN_PLACE"]}


class Mounted(Brain):
    def proxy(self):
        if os.environ["FAKE_BRAIN"] == "away":
            return "http://127.0.0.1:1/mcp"
        remote = FastMCP("remote")
        remote.tool(lambda query: query, name="kb_search")
        remote.tool(lambda text: text, name="brain_ingest")
        return remote


def connector():
    return Brain() if os.environ["FAKE_BRAIN"] == "off" else Mounted()
"""
LOG = "asked.log"
Serve = Callable[[str], None]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _start(folder: Path, mode: str) -> tuple[subprocess.Popen[bytes], int]:
    """A shared server that never restarts on changed code: its connector ends that watch for every mode."""
    package, state, port = folder / "package", folder / f"state-{mode}", _free_port()
    state.mkdir()
    dropped = ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_SWARM_BRAIN")
    env = {name: value for name, value in os.environ.items() if name not in dropped}
    env |= {
        "PYTHONPATH": f"{package}{os.pathsep}{ROOT}",
        "HOME": str(state),
        "AGENTIHOOKS_HOME": str(state),
        "BROADCAST_FILE": str(state / "broadcast.json"),
        "MCP_TRANSPORT": "streamable-http",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
        "FAKE_BRAIN": mode,
        "FAKE_BRAIN_PLACE": PLACE,
        "CLAUDE_HOOK_LOG_FILE": str(folder / LOG),
    }
    log = folder / f"{mode}.log"
    with log.open("wb") as out:
        server = subprocess.Popen([sys.executable, "-m", "hooks.mcp"], cwd=ROOT, env=env, stdout=out, stderr=out)
    deadline = time.monotonic() + 60
    while True:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return server, port
        assert server.poll() is None and time.monotonic() < deadline, log.read_text()
        time.sleep(0.05)


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What the shared servers of this module run from, and the one log they and the renders write."""
    return tmp_path_factory.mktemp("shared-server")


@pytest.fixture(scope="module")
def ports(folder: Path) -> Iterator[Callable[[str], int]]:
    """The port of a shared server whose installed brain connector has its proxy on, off, or on a brain that is away.

    The client part of anyio is loaded here, as pytest writes its compiled copy, which no installer of a test may."""
    import anyio._backends._asyncio  # noqa: F401

    _write(folder / "package" / "fake_brain.py", CONNECTOR)
    info = folder / "package" / "fake_brain-1.0.dist-info"
    _write(info / "METADATA", "Metadata-Version: 2.1\nName: fake-brain\nVersion: 1.0\n")
    _write(info / "entry_points.txt", "[agentihooks.connectors]\nbrain = fake_brain:connector\n")
    running: dict[str, tuple[subprocess.Popen[bytes], int]] = {}

    def port(mode: str) -> int:
        if mode not in running:
            running[mode] = _start(folder, mode)
        return running[mode][1]

    yield port
    for server, _ in running.values():
        server.terminate()
        server.wait(timeout=15)


@pytest.fixture
def serve(ports: Callable[[str], int], folder: Path, monkeypatch: pytest.MonkeyPatch) -> Serve:
    """Point the renders at the shared server of this mode; "down" is a port nobody listens on."""
    monkeypatch.setattr("hooks.common.LOG_FILE", str(folder / LOG))
    monkeypatch.setenv("MCP_HOST", "127.0.0.1")
    monkeypatch.setenv("BRAIN_TEST_KEY", "k-test")

    def point(mode: str) -> None:
        monkeypatch.setenv("MCP_PORT", str(_free_port() if mode == "down" else ports(mode)))

    return point


@pytest.fixture
def brain(doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A role that mounts the direct brain server and names the brain connector."""
    from scripts.swarm import brain_binding

    monkeypatch.delenv(brain_binding.VARIABLE, raising=False)
    profiles = doctrine_world["profiles"]
    disclose(profiles)
    _write(profiles / "dc-base" / ".claude" / ".mcp.json", json.dumps({"mcpServers": {"agentibrain": DIRECT}}))
    manifest = profiles / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text() + "connectors:\n  brain: {}\n")
    _commit(doctrine_world["bundle"], "name the brain")
    return doctrine_world


def _home(target: str) -> Path:
    from scripts.profiles import render

    out = getattr(render, f"render_{target}")("engineer", force=True)
    assert out is not None
    return out


def _servers(target: str, home: Path | None = None) -> dict[str, Any]:
    out = home or _home(target)
    if target == "codex":
        return tomllib.loads((out / "config.toml").read_text())["mcp_servers"]
    file = {"claude": ".claude.json", "copilot": "mcp-config.json"}[target]
    return json.loads((out / file).read_text())["mcpServers"]


def _without_direct_brain(target: str, home: Path | None = None) -> dict[str, Any]:
    """The servers of a home the proxy serves; one that kept the direct brain fails with what was logged last."""
    from hooks import common

    servers, log = _servers(target, home), Path(common.LOG_FILE)
    said = log.read_text().splitlines()[-10:] if log.is_file() else ["nothing was logged"]
    assert "agentibrain" not in servers, "\n".join(["the direct brain stayed:", *said])
    return servers


def _command_elsewhere(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str) -> None:
    """Link an installed command whose Python is another one, and give this one a client the server's is too new for."""

    async def refused(*_: object) -> list[str]:
        raise TypeError("unexpected keyword argument 'mode'")

    python = tmp_path / "command" / "bin" / "python"
    _write(python, f"#!/bin/sh\n{script}\n")
    python.chmod(0o755)
    monkeypatch.setattr(tool_deps, "command_python", lambda: python)
    monkeypatch.setattr(brain_server, "_ask", refused)


def _bind(monkeypatch: pytest.MonkeyPatch, world: dict[str, Any], mcp: str) -> None:
    from scripts.swarm import brain_binding

    bound = {"status": "bound", "api": "https://swarm-brain-api.example.test", "api_env": "SWARM_BRAIN_API_TOKEN"}
    bound |= {"mcp": mcp, "mcp_header": "X-API-Key", "mcp_scheme": "", "mcp_env": "SWARM_BRAIN_MCP_KEY"}
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(bound))
    monkeypatch.setattr(world["install"], "_resolve_hooks_python", lambda: Path(sys.executable))


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_home_served_by_the_proxy_lists_the_shared_server_and_no_direct_brain(
    brain: dict[str, Path], serve: Serve, target: str
) -> None:
    serve("off")
    today = _servers(target)
    serve("on")
    served = _servers(target)

    assert set(today) - set(served) == {"agentibrain"}
    assert set(served) < set(today) and "agentihooks" in served
    assert "tools" not in served["agentihooks"]


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("mode", ["off", "away", "down"])
def test_a_proxy_that_serves_nothing_leaves_the_direct_brain(brain: dict[str, Path], serve: Serve, mode: str) -> None:
    from scripts.profiles import render

    serve(mode)
    out = _home("claude")

    assert _servers("claude", out)["agentibrain"] == DIRECT
    assert _servers("codex")["agentibrain"]["env_http_headers"] == {"X-API-Key": "BRAIN_TEST_KEY"}
    assert brain_server.KEY not in json.loads((out / render.STAMP).read_text())


@pytest.mark.feature("brain-server-once-per-home")
def test_a_home_that_does_not_name_the_brain_keeps_the_direct_one(brain: dict[str, Path], serve: Serve) -> None:
    from scripts.profiles import render

    manifest = brain["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace("  brain: {}\n", "  brain: false\n"))
    serve("on")
    out = _home("claude")

    assert _servers("claude", out)["agentibrain"] == DIRECT
    assert brain_server.KEY not in json.loads((out / render.STAMP).read_text())


@pytest.mark.feature("brain-server-once-per-home")
def test_copilot_names_its_role_home_and_leaves_out_the_served_direct_brain(
    brain: dict[str, Path], serve: Serve
) -> None:
    from hooks.mcp import _session
    from hooks.mcp._library import OWN_HOME

    serve("on")
    home = _home("copilot")
    servers = _servers("copilot", home)

    assert servers["agentihooks"]["headers"][_session.header(OWN_HOME["copilot"])] == str(home)
    assert "agentibrain" not in servers


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("policy", [{"tools": ["brain_feed"]}, {"tools": []}, {"excludeTools": ["brain_feed"]}])
def test_copilot_keeps_an_explicit_direct_brain_filter(
    brain: dict[str, Path], serve: Serve, policy: dict[str, list[str]]
) -> None:
    serve("on")
    _write(
        brain["profiles"] / "dc-base" / ".claude" / ".mcp.json",
        json.dumps({"mcpServers": {"agentibrain": {**DIRECT, **policy}}}),
    )
    _commit(brain["bundle"], "filter the direct brain")

    direct = _servers("copilot")["agentibrain"]

    assert direct["url"] == DIRECT["url"]
    for key, value in policy.items():
        assert direct[key] == value


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("policy", [{"tools": []}, {"tools": ["doctrine_reload"]}, {"excludeTools": ["brain_feed"]}])
def test_copilot_keeps_the_direct_brain_when_the_shared_entry_is_filtered(
    brain: dict[str, Path], serve: Serve, policy: dict[str, list[str]]
) -> None:
    serve("on")
    shared = _servers("copilot")["agentihooks"]
    _write(
        brain["profiles"] / "dc-base" / ".copilot" / "mcp-config.overrides.json",
        json.dumps({"mcpServers": {"agentihooks": {**shared, **policy}, "agentibrain": DIRECT}}),
    )
    _commit(brain["bundle"], "filter the shared server")

    servers = _servers("copilot")

    for key, value in policy.items():
        assert servers["agentihooks"][key] == value
    assert servers["agentibrain"]["url"] == DIRECT["url"]


@pytest.mark.feature("brain-server-once-per-home")
def test_a_bound_launch_gives_up_its_entry_only_for_the_brain_it_is_bound_to(
    brain: dict[str, Path], world: dict[str, Any], serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve("on")
    _bind(monkeypatch, world, "https://other-brain.example.test/mcp")
    for target in ("claude", "codex"):
        assert _servers(target)["agentibrain"]["url"] == "https://other-brain.example.test/mcp"

    _bind(monkeypatch, world, PLACE)
    entry = _without_direct_brain("claude")["agentihooks"]
    assert set(entry) == {"type", "url", "headers", "headersHelper"}
    assert entry["headersHelper"].endswith(" -m hooks.mcp --headers")
    assert _without_direct_brain("codex")["agentihooks"]["tools"] == {
        "brain_brain_ingest": {"approval_mode": "approve"},
        "brain_kb_search": {"approval_mode": "approve"},
    }


@pytest.mark.feature("brain-server-once-per-home")
def test_a_bound_launch_is_answered_after_another_test_linked_a_file_the_server_loaded(
    brain: dict[str, Path], world: dict[str, Any], serve: Serve, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve("on")
    os.link(folder / "package" / "fake_brain.py", folder / "linked.py")
    _bind(monkeypatch, world, PLACE)

    _without_direct_brain("claude")


@pytest.mark.feature("brain-server-once-per-home")
def test_the_direct_brain_is_back_at_the_next_render_after_the_proxy_went_away(
    brain: dict[str, Path], serve: Serve
) -> None:
    from scripts.profiles import render

    serve("on")
    assert "agentibrain" not in _servers("claude")
    assert render.render_claude("engineer") is None
    serve("down")
    again = render.render_claude("engineer")

    assert again is not None
    assert _servers("claude", again)["agentibrain"] == DIRECT


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("filtered", [{"disabled_tools": ["brain_ingest"]}, {"enabled_tools": ["kb_search"]}])
def test_the_tool_filter_of_the_direct_brain_follows_its_tools(
    brain: dict[str, Path], serve: Serve, filtered: dict[str, list[str]]
) -> None:
    spec = {"mcpServers": {"agentibrain": {**DIRECT, **filtered}}}
    _write(brain["profiles"] / "dc-base" / ".claude" / ".mcp.json", json.dumps(spec))
    serve("on")
    out = _home("claude")

    assert "agentibrain" not in _servers("claude", out)
    denied = json.loads((out / "settings.json").read_text())["permissions"]["deny"]
    assert [rule for rule in denied if "brain" in rule] == ["mcp__agentihooks__brain_brain_ingest"]
    assert _servers("codex")["agentihooks"]["disabled_tools"] == ["brain_brain_ingest"]


@pytest.mark.feature("brain-server-once-per-home")
def test_a_shared_server_that_answers_too_late_leaves_the_direct_brain(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(brain_server, "ANSWER_SECONDS", 0.001)
    serve("on")

    assert _servers("claude")["agentibrain"] == DIRECT


@pytest.mark.feature("brain-server-once-per-home")
def test_the_key_the_shared_server_is_asked_with_reaches_no_file(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MCP_BEARER_ENV", json.dumps({"agentihooks": "BRAIN_TEST_KEY"}))
    serve("on")
    out = _home("codex")

    assert "agentibrain" not in _servers("codex", out)
    files = [path for path in out.parent.rglob("*") if path.is_file()]
    assert out.parent / "claude" / ".claude.json" in files
    assert files and not [path for path in files if b"k-test" in path.read_bytes()]


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_render_with_an_older_client_asks_from_the_python_of_the_command(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, target: str
) -> None:
    serve("on")
    _command_elsewhere(monkeypatch, tmp_path, f'exec "{sys.executable}" "$@"')

    assert "agentihooks" in _without_direct_brain(target)


@pytest.mark.feature("brain-server-once-per-home")
@pytest.mark.parametrize("script", ["exit 1", "exit 0", "echo no answer"])
def test_a_command_that_gives_no_answer_leaves_the_direct_brain(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str
) -> None:
    serve("on")
    _command_elsewhere(monkeypatch, tmp_path, script)

    assert _servers("claude")["agentibrain"] == DIRECT


@pytest.mark.feature("brain-server-once-per-home")
def test_a_question_without_an_answer_is_asked_once_more(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    serve("on")
    asked = tmp_path / "asked"
    answer = f'exec "{sys.executable}" "$@"'
    _command_elsewhere(monkeypatch, tmp_path, f'[ -e "{asked}" ] || {{ touch "{asked}"; exit 1; }}\n{answer}')

    _without_direct_brain("claude")


@pytest.mark.feature("brain-server-once-per-home")
def test_the_key_reaches_the_python_of_the_command_on_no_command_line(
    brain: dict[str, Path], serve: Serve, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_MCP_BEARER_ENV", json.dumps({"agentihooks": "BRAIN_TEST_KEY"}))
    serve("on")
    line = tmp_path / "line.txt"
    _command_elsewhere(monkeypatch, tmp_path, f'echo "$@" > "{line}"\nexec "{sys.executable}" "$@"')

    _without_direct_brain("claude")
    assert line.read_text().split() == ["-m", "scripts.profiles.brain_server"]
