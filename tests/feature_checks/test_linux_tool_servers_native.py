"""The fresh session check that the rendered tool servers of a Linux home need no Windows program."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import linux_tool_servers
from scripts.swarm import fresh_proof
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit

CHECK = "linux-tool-servers-native"
LINUX = {"command": "playwright-mcp", "args": ["--browser", "chromium", "--headless"]}
WINDOWS = {"command": "cmd.exe", "args": ["/c", "npx", "@playwright/mcp@latest"]}
BROWSER = WINDOWS | {"platform_overrides": {"linux": LINUX}}
PLANTED = {
    "a Windows program as an argument": {"command": "npx", "args": ["server", "--run=chrome.EXE"]},
    "a Windows program in a shell line": {"command": "sh", "args": ["-c", "exec cmd.exe /c npx"]},
    "a Windows folder": {"command": "npx", "args": ["server", "--root", "C:\\Users"]},
    "a Windows drive": {"command": "npx", "args": ["server", "--root", "/mnt/c/Users"]},
}


def with_tool_servers(bundle: Path, servers: dict[str, Any]) -> None:
    """Give the bundle the operator's profile with these tool servers."""
    profile = bundle / "profiles" / linux_tool_servers.PROFILE
    (profile / ".claude").mkdir(parents=True, exist_ok=True)
    if not (profile / "profile.yml").exists():
        (profile / "profile.yml").write_text(f"name: {linux_tool_servers.PROFILE}\n")
    (profile / ".claude" / ".mcp.json").write_text(json.dumps({"mcpServers": servers}))


@pytest.mark.feature("linux-tool-servers")
def test_the_registered_check_passes_when_a_windows_server_is_left_out(world: dict[str, Any]) -> None:
    with_tool_servers(world["bundle"], {"playwright-cmd": BROWSER, "windows-only": WINDOWS})
    assert fresh_proof.CHECKS[CHECK] is linux_tool_servers.native
    assert linux_tool_servers.native()


@pytest.mark.feature("linux-tool-servers")
@pytest.mark.parametrize("planted", PLANTED.values(), ids=PLANTED.keys())
def test_the_registered_check_fails_on_a_planted_windows_program(
    world: dict[str, Any], planted: dict[str, Any]
) -> None:
    with_tool_servers(world["bundle"], {"playwright-cmd": BROWSER, "planted": planted})
    assert not linux_tool_servers.native()


@pytest.mark.feature("linux-tool-servers")
def test_the_registered_check_fails_when_linux_has_no_browser(world: dict[str, Any]) -> None:
    with_tool_servers(world["bundle"], {"playwright-cmd": WINDOWS})
    assert not linux_tool_servers.native()


@pytest.mark.feature("linux-tool-servers")
@pytest.mark.parametrize("harness", [0, 1], ids=["claude", "codex"])
def test_a_windows_command_in_either_home_fails_the_check(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, harness: int
) -> None:
    homes: list[dict[str, Any]] = [{"playwright-cmd": LINUX}, {"playwright-cmd": LINUX}]
    monkeypatch.setattr(linux_tool_servers, "_servers", lambda _: homes)
    assert linux_tool_servers.native()
    homes[harness] = {"playwright-cmd": LINUX, "planted": WINDOWS}
    assert not linux_tool_servers.native()


@pytest.mark.feature("linux-tool-servers")
def test_windows_passes_by_saying_so(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert linux_tool_servers.native()
    assert "not Linux" in capsys.readouterr().out
