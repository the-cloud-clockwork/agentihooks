import json
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import _install
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit

TARGETS = ("claude", "codex", "copilot")
WINDOWS = {
    "windows-shell": {"command": "cmd.exe", "args": ["/c", "server"]},
    "windows-path": {"command": r"C:\Tools\server.exe"},
    "windows-script": {"command": "server.CMD"},
    "windows-browser": {
        "command": "npx",
        "args": ["server", "--executable-path", "/mnt/c/Program Files/Chrome/chrome.exe"],
    },
}
LINUX = {
    "linux-server": {"command": "npx", "args": ["-y", "linux-server"]},
    "python-server": {"command": "/usr/bin/python3", "args": ["-m", "server"]},
    "remote-server": {"type": "http", "url": "http://127.0.0.1:8765/mcp"},
}
BROWSER = {
    "command": "cmd.exe",
    "args": ["/c", "npx", "@playwright/mcp@latest", "--browser", "chrome", "--isolated"],
    "platform_overrides": {
        "linux": {
            "command": "npx",
            "args": ["-y", "@playwright/mcp@latest", "--browser", "chromium", "--headless", "--isolated"],
        }
    },
}


def _servers(target: str) -> dict[str, Any]:
    if target == "codex":
        return tomllib.loads((Path.home() / ".codex/config.toml").read_text())["mcp_servers"]
    path = Path.home() / {"claude": ".claude.json", "copilot": ".copilot/mcp-config.json"}[target]
    return json.loads(path.read_text())["mcpServers"]


def _sources(world: dict[str, Any], servers: dict[str, Any]) -> None:
    bundle = world["bundle"]
    for root in (bundle, bundle / "profiles/engineer"):
        path = root / ".claude/.mcp.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": servers}))
    _commit(bundle, "platform servers")


@pytest.mark.feature("linux-tool-servers")
def test_a_linux_override_cannot_fall_back_to_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.targets import mcp_platform

    monkeypatch.setattr(sys, "platform", "linux")
    invalid = BROWSER | {"platform_overrides": {"linux": {"args": ["--headless"]}}}
    assert mcp_platform.for_host(invalid) is None


@pytest.mark.feature("linux-tool-servers")
@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("host", ["linux", "win32"])
def test_rendered_profile_servers_follow_the_host(
    machine: Any, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, host: str
) -> None:
    from scripts.profiles import render

    _sources(world, WINDOWS | LINUX | {"playwright-cmd": BROWSER})
    monkeypatch.setattr(sys, "platform", host)
    servers = render._mcp_servers(target, world["bundle"], [("plain", world["bundle"] / "profiles/engineer")])
    assert set(LINUX) <= servers.keys()
    assert (set(WINDOWS) <= servers.keys()) if host == "win32" else not (set(WINDOWS) & servers.keys())
    assert servers["playwright-cmd"]["command"] == ("npx" if host == "linux" else "cmd.exe")


@pytest.mark.feature("linux-tool-servers")
@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("host", ["linux", "win32"])
def test_installed_servers_follow_the_host(
    machine: Any, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, host: str
) -> None:
    _sources(world, WINDOWS | LINUX | {"playwright-cmd": BROWSER})
    with monkeypatch.context() as host_patch:
        host_patch.setattr(sys, "platform", host)
        _install(machine, target)
    servers = _servers(target)
    assert set(LINUX) <= servers.keys()
    assert (set(WINDOWS) <= servers.keys()) if host == "win32" else not (set(WINDOWS) & servers.keys())
    browser = servers["playwright-cmd"]
    assert browser["command"] == ("npx" if host == "linux" else "cmd.exe")
    assert ("--headless" in browser["args"]) == (host == "linux")
    assert "platform_overrides" not in browser


@pytest.mark.feature("linux-tool-servers")
@pytest.mark.parametrize("target", TARGETS)
def test_reinstall_removes_managed_windows_servers(
    machine: Any, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    _sources(world, WINDOWS | LINUX | {"playwright-cmd": BROWSER})
    with monkeypatch.context() as host_patch:
        host_patch.setattr(sys, "platform", "win32")
        _install(machine, target)
    monkeypatch.setattr(sys, "platform", "linux")
    _install(machine, target)
    servers = _servers(target)
    assert not (set(WINDOWS) & servers.keys())
    assert set(LINUX) <= servers.keys()
    assert servers["playwright-cmd"]["command"] == "npx"
    if target == "claude":
        machine._reseed_managed_mcp_sources()
        assert not (set(WINDOWS) & _servers(target).keys())
        assert not (set(WINDOWS) & machine._collect_all_managed_mcp_servers().keys())


@pytest.mark.feature("linux-tool-servers")
def test_linux_install_removes_an_identical_legacy_windows_entry(
    machine: Any, world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.targets import claude_mcp

    _sources(world, WINDOWS | LINUX)
    path = Path.home() / ".claude.json"
    foreign = {"type": "http", "url": "http://127.0.0.1:9876/mcp"}
    path.write_text(json.dumps({"mcpServers": WINDOWS | {"foreign": foreign}}))
    monkeypatch.setattr(sys, "platform", "linux")
    claude_mcp.merge(WINDOWS | LINUX)
    _install(machine, "claude")
    servers = _servers("claude")
    assert not (set(WINDOWS) & servers.keys())
    assert servers["foreign"] == foreign
    assert set(LINUX) <= servers.keys()
