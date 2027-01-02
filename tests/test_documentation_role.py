import json
from typing import Any

import pytest

from scripts.profiles import render
from tests.test_profile_render import world as render_world

world = render_world


def test_documentation_role_has_its_own_skill_and_only_task_browser(world):
    world["install"]._save_state({})
    out = render.render_claude("documentation")
    assert "Role: Documentation" in (out / "CLAUDE.md").read_text()
    assert (out / "doctrine/skills/create-simple-docs/SKILL.md").is_file()
    config = json.loads((out / ".claude.json").read_text())
    assert set(config["mcpServers"]) == {"agentihooks", "playwright-cmd"}
    engineer = render.render_claude("engineer")
    assert engineer is not None
    assert not (engineer / "skills/create-simple-docs").exists()
    assert not (engineer / "doctrine/skills/create-simple-docs").exists()


@pytest.mark.feature("documentation-doctrine-reading-only")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_documentation_home_names_the_canonical_document_server(world: dict[str, Any], target: str) -> None:
    import tomllib

    world["install"]._save_state({})
    out = getattr(render, f"render_{target}")("documentation")
    if target == "claude":
        servers = json.loads((out / ".claude.json").read_text())["mcpServers"]
    else:
        servers = tomllib.loads((out / "config.toml").read_text())["mcp_servers"]
    assert "agentihooks" in servers
    assert set(servers) == {"agentihooks", "playwright-cmd"}


def test_bundle_can_extend_documentation_destination_and_skill(world):
    profile = world["bundle"] / "profiles/documentation"
    profile.mkdir(parents=True)
    (profile / "profile.yml").write_text("name: documentation\nextends: [package:documentation]\n")
    (profile / "CLAUDE.md").write_text("Publish documentation in handbook with the team format.\n")
    skill = profile / ".claude/skills/create-simple-docs"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: create-simple-docs\n---\nWrite handbook pages.\n")
    out = render.render_claude("documentation")
    persona = (out / "CLAUDE.md").read_text()
    assert persona.index("Role: Documentation") < persona.index("Publish documentation in handbook")
    assert "Write handbook pages." in (out / "doctrine/skills/create-simple-docs/SKILL.md").read_text()


def test_documentation_role_can_join_the_engineering_lane_and_wear_overlays(world):
    from scripts.swarm import agent_up, overlays

    world["install"]._save_state({})
    selected = agent_up.resolve("documentation")
    assert (selected.role, selected.lane) == ("documentation", "eng")
    assert overlays.setting(
        "overlays-documentation", "team-docs", {}, [{"name": "team-docs", "wears": ["documentation"]}]
    ) == {"documentation": ["team-docs"]}
