"""The default profile starts from a compiled text, and what left its start is read whole on demand."""

import asyncio
import json
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.doctrine import slicer
from tests.test_profile_render import world as world

ROOT = Path(__file__).resolve().parents[2]
PROFILE = ROOT / "profiles" / "default"
SOURCE = ROOT / "tests" / "fixtures" / "default-profile-source.md"
LIMIT = 16_000
SHARED = "# FastMCP — Four Components, One Way (HARD RULE)"

pytestmark = pytest.mark.xdist_group("mcp-sdk")


def _lines(text: str) -> Counter[str]:
    return Counter(line for line in text.splitlines() if line.strip())


def _home(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str) -> Path:
    from scripts.profiles import render

    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", ROOT / "profiles" / "package" / "manifestos")
    world["install"]._save_state({})
    home = {"claude": render.render_claude, "codex": render.render_codex}[target]("default")
    assert home is not None
    return home


def _servers(home: Path, target: str) -> set[str]:
    if target == "claude":
        return set(json.loads((home / ".claude.json").read_text())["mcpServers"])
    return set(tomllib.loads((home / "config.toml").read_text())["mcp_servers"])


@pytest.mark.feature("default-profile-compiled-start")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("setting", [True, False])
def test_the_default_profile_starts_inside_the_limit_whatever_the_setting(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str, setting: bool
) -> None:
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", setting)
    home = _home(world, monkeypatch, target)
    text = (home / {"claude": "CLAUDE.md", "codex": "AGENTS.md"}[target]).read_text()
    assert len(text) <= LIMIT, f"{target}: {len(text)} characters"
    assert text.splitlines().count(SHARED) == 1
    assert (PROFILE / "CLAUDE.md").read_text().strip() in text
    assert "default — Default profile, retry circuit breaker — told above: 1 → doctrine://default/…" in text
    assert "agentihooks" in _servers(home, target)


@pytest.mark.feature("default-profile-compiled-start")
def test_every_line_of_the_default_profile_stands_once_and_the_moved_ones_are_read_whole(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = slicer.slice((PROFILE / "role-sections.md").read_text(), "1")
    unnumbered = moved.replace("## 1. ", "## ", 1)
    assert unnumbered.strip() in SOURCE.read_text()
    assert _lines((PROFILE / "CLAUDE.md").read_text()) + _lines(unnumbered) == _lines(SOURCE.read_text())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_home(world, monkeypatch, "claude")))
    from hooks.mcp import build_server

    found = asyncio.run(build_server(["doctrine", "disclosure"]).read_resource("doctrine://default/1"))
    assert "".join(str(part.content) for part in found.contents).strip() == moved.strip()
