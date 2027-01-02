import json
import tomllib
from pathlib import Path

import pytest

from tests.test_profile_render import world as render_world

world = render_world
JUDGE = Path(__file__).resolve().parents[1] / "profiles" / "package" / "roles" / "judge"


def test_judge_role_resolves_on_the_install_path(world):
    install = world["install"]
    install._save_state({})

    assert (install._resolve_profile_dir("judge"), "judge" in install._available_profiles()) == (JUDGE, True)


def test_judge_role_renders_its_doctrine_with_no_mcp_or_conditions(world, monkeypatch):
    from hooks.context import conditions
    from scripts.profiles import render

    world["install"]._save_state({})
    out = render.render_claude("judge")

    assert (JUDGE / "CLAUDE.md").read_text().strip() in (out / "CLAUDE.md").read_text()
    assert json.loads((out / render.STAMP).read_text())["chain"] == ["judge"]
    assert "mcpServers" not in json.loads((out / "settings.json").read_text())
    assert sorted(path.name for path in JUDGE.iterdir()) == ["CLAUDE.md", "profile.yml"]
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "judge")
    layers = conditions.layer_dirs({})[0]
    assert ("profile:judge", JUDGE / ".claude" / "conditions") in layers
    entries, invalid = conditions.scan_layers(layers)
    assert ([e for e in entries if e["source"] == "profile:judge"], invalid) == ([], [])


@pytest.mark.feature("judge-home-compiled-start")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("environment", [True, False])
def test_judge_starts_inside_the_limit_and_reaches_the_rest(
    world: dict, monkeypatch: pytest.MonkeyPatch, target: str, environment: bool
) -> None:
    from hooks import config
    from scripts.profiles import doctrine, render

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", environment)
    world["install"]._save_state({})
    out = getattr(render, f"render_{target}")("judge")
    text = (out / ("CLAUDE.md" if target == "claude" else "AGENTS.md")).read_text()
    servers = (
        json.loads((out / ".claude.json").read_text())["mcpServers"]
        if target == "claude"
        else tomllib.loads((out / "config.toml").read_text())["mcp_servers"]
    )

    assert len(text) <= render.START_CEILING
    assert (JUDGE / "CLAUDE.md").read_text().strip() in text
    assert text.splitlines().count("# FastMCP — Four Components, One Way (HARD RULE)") == 1
    assert " → doctrine://" in text
    assert "agentihooks" in servers
    assert doctrine.read(out, "rule/tick-pattern").strip()
