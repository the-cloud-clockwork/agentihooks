"""The memory-mcp server is gone: an install registers the shared server alone and nothing shipped names the old one."""

import argparse
import json
import sys
import tomllib
from importlib.util import find_spec
from pathlib import Path

import pytest

from scripts import install

pytestmark = pytest.mark.unit

ROOT = Path(__file__).parents[2]


def _registered(target: str) -> set[str]:
    if target == "claude":
        return set(json.loads((Path.home() / ".claude.json").read_text())["mcpServers"])
    return set(tomllib.loads((Path.home() / ".codex" / "config.toml").read_text())["mcp_servers"])


@pytest.mark.feature("memory-mcp-server-removed")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_an_install_writes_no_memory_mcp_entry(target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_install_cli_tool", lambda *_a, **_k: None)
    monkeypatch.setattr(install, "_ensure_mcp_daemon", lambda *_a, **_k: None)
    monkeypatch.setattr(install, "_resolve_hooks_python", lambda *_a, **_k: Path(sys.executable))

    install.install_global(argparse.Namespace(profile="default", settings_profile="", install_target=target))

    assert _registered(target) == {"agentihooks"}


@pytest.mark.feature("memory-mcp-server-removed")
@pytest.mark.parametrize("folder", ["hooks", "scripts", "profiles"])
def test_no_shipped_file_names_memory_mcp(folder: str) -> None:
    files = [path for path in (ROOT / folder).rglob("*") if path.is_file() and "__pycache__" not in path.parts]
    assert files
    assert [str(path.relative_to(ROOT)) for path in files if b"memory-mcp" in path.read_bytes()] == []


@pytest.mark.feature("memory-mcp-server-removed")
@pytest.mark.parametrize("module", ["hooks.memory.server", "hooks.memory.__main__"])
def test_the_server_module_is_gone(module: str) -> None:
    assert find_spec(module) is None
