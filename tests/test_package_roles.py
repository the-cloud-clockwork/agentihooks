import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.test_profile_render import world as render_world

world = render_world
ROLES = Path(__file__).resolve().parents[1] / "profiles" / "package" / "roles"
ALL_ROLES = ("master", "engineer", "cicd", "planner", "qa", "reviewer")
SHIPPED_ROLES = tuple(sorted(path.parent.name for path in ROLES.glob("*/profile.yml")))
GUARDED = ("master", "planner", "qa", "reviewer")
GUARDS = {"pre-edit+write+notebookedit-no_code_edits.py", "pre-mcp__serena-no_serena_writes.py"}
GATED = ("engineer", "cicd", "qa", "reviewer")
GATES = {
    "pre-agent+task+sendmessage-subagent_budget.py",
    "pre-any-quiet_claim.sh",
    "pre-bash.agentihooks+bash.bash+bash.sh+bash.zsh+bash.eval-identity_pin.py",
    "pre-bash.git+bash.gh-one_push.py",
    "pre-bash.gh+bash.agentihooks-intent_gate.py",
    "pre-bash.gh-rerun_budget.py",
    "pre-edit+write+multiedit+notebookedit+mcp__serena+bash.git-build_gate.py",
    "pre-monitor+taskoutput+bashoutput+bash.gh+bash.sleep+bash.agentihooks-watch_budget.py",
    "stop-claim_stop.py",
    "stop-push_stop.py",
}
PROMPTS = "pre-bash.rm+bash.rmdir+bash.bash+bash.sh+bash.zsh+bash.eval-prompt_guard.py"
PULL_GUARD = (
    "pre-bash.gh+bash.bash+bash.sh+bash.zsh+bash.eval+mcp__gateway-tools__github-create_pull_request"
    "+mcp__github__create_pull_request-no_dev_pull_request.py"
)
LIMIT_GUARD = "pre-agent+task+bash.agentihooks-order_limit.py"
SHELL_GUARDED = ("master", "qa", "reviewer")
SHELL_GUARD = "pre-bash-no_shell_writes.py"


@pytest.mark.feature("package-roles-start-inside-limit")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("role", SHIPPED_ROLES)
def test_a_package_role_alone_starts_inside_the_limit_and_keeps_the_rest_one_read_away(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, role: str, target: str
) -> None:
    from hooks import config
    from scripts.profiles import binding, compiled, doctrine, render

    monkeypatch.setattr(config, "PACKAGE_MANIFESTOS", ROLES.parent / "manifestos")
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", False)
    world["install"]._save_state({})
    out = render.render(target, f"package:{role}")
    assert out is not None

    text = (out / binding.PERSONAS[target]).read_text()
    assert len(text) <= render.START_CEILING
    assert (out.parent / "claude" / compiled.TRIGGERS).is_file()
    assert (ROLES / role / "CLAUDE.md").read_text().strip() in text
    assert text.splitlines().count("# FastMCP — Four Components, One Way (HARD RULE)") == 1
    servers = (
        json.loads((out / ".claude.json").read_text())["mcpServers"]
        if target == "claude"
        else tomllib.loads((out / "config.toml").read_text())["mcp_servers"]
    )
    assert "agentihooks" in servers
    own = ROLES / role / ".claude"
    rules = [*(ROLES.parent / "rules").glob("*.md"), *(own / "rules").glob("*.md")]
    kept = {f"rule/{rule.stem}": rule for rule in rules if rule.name != "README.md"}
    kept |= {f"skill/{skill.parent.name}": skill for skill in (own / "skills").glob("*/SKILL.md")}
    assert [name for name, source in kept.items() if doctrine.read(out, name) != source.read_text()] == []


@pytest.mark.parametrize("role", ALL_ROLES)
def test_role_renders_with_its_role_file_and_no_bundle(world, role):
    from scripts.profiles import doctrine, render

    world["install"]._save_state({})
    out = render.render_claude(role)
    assert out is not None

    persona = (out / "CLAUDE.md").read_text()
    assert (ROLES / role / "CLAUDE.md").read_text().strip() in persona
    rule = (ROLES / role / ".claude" / "rules" / f"{role}-role.md").read_text()
    assert doctrine.read(out, f"rule/{role}-role") == rule
    assert json.loads((out / render.STAMP).read_text())["chain"] == [role]
    assert "mcpServers" not in json.loads((out / "settings.json").read_text())
    assert not (ROLES / role / ".claude" / ".mcp.json").exists()


QUESTIONS_RULE = (
    "Never write to the operator first: answer only what he writes. Ask operator questions with the question tool, "
    "never chat text, only in the turn of a prompt he typed in your pane or after his typed operator on; when it is "
    "refused, hold them until he writes."
)


@pytest.mark.parametrize("role", ALL_ROLES)
def test_only_the_rendered_master_home_carries_the_operator_questions_rule(world, role):
    from scripts.profiles import render

    world["install"]._save_state({})
    persona = (render.render_claude(role) / "CLAUDE.md").read_text()

    found = [line for line in persona.splitlines() if "typed operator on" in line]
    assert found == ([f"- {QUESTIONS_RULE}"] if role == "master" else [])


@pytest.mark.parametrize("role", ALL_ROLES)
def test_guard_conditions_load_for_master_planner_and_qa_only(world, monkeypatch, role):
    from hooks.context import conditions

    world["install"]._save_state({})
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", role)
    layers, _ = conditions.layer_dirs({})
    entries, invalid = conditions.scan_layers(layers)

    loaded = [e["file"] for e in entries if e["source"] == f"profile:{role}"]
    expected = (GUARDS if role in GUARDED else set()) | (GATES if role in GATED else set()) | {PROMPTS}
    expected |= {SHELL_GUARD} if role in SHELL_GUARDED else set()
    expected |= {PULL_GUARD, LIMIT_GUARD} if role == "master" else set()
    assert sorted(loaded) == sorted(expected)
    assert invalid == []


@pytest.mark.parametrize("role", ALL_ROLES)
def test_role_rule_commands_are_agentihooks_commands(role):
    rule = (ROLES / role / ".claude" / "rules" / f"{role}-role.md").read_text()
    spans = re.findall(r"`([^`]+)`", rule)

    assert spans
    assert all(span.startswith("agentihooks ") for span in spans), spans


def _guard(tmp_path, role, condition, tool, tool_input, cwd):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd)}
    env = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(tmp_path / "config"), "PATH": "/usr/bin:/bin"}
    script = ROLES / role / ".claude" / "conditions" / condition
    return subprocess.run(
        [sys.executable, str(script)], input=json.dumps(payload), capture_output=True, text=True, env=env
    )


@pytest.mark.parametrize("role", GUARDED)
def test_no_code_edits_guard_allows_only_the_scratchpad(tmp_path, role):
    edit = "pre-edit+write+notebookedit-no_code_edits.py"
    repo = tmp_path / "repo"

    denied = _guard(tmp_path, role, edit, "Edit", {"file_path": str(repo / "app.py")}, repo)
    relative = _guard(tmp_path, role, edit, "Write", {"file_path": "app.py"}, repo)
    scratch = _guard(tmp_path, role, edit, "Write", {"file_path": str(tmp_path / "scratchpad" / "n.md")}, repo)

    assert (denied.returncode, relative.returncode, scratch.returncode) == (2, 2, 0)
    assert f"{role} cannot edit" in denied.stderr


@pytest.mark.parametrize(("role", "code"), [("master", 0), ("planner", 0), ("qa", 2), ("reviewer", 2)])
def test_plans_folder_is_open_to_master_and_planner_only(tmp_path, role, code):
    edit = "pre-edit+write+notebookedit-no_code_edits.py"
    plan = tmp_path / "config" / "plans" / "p.md"

    assert _guard(tmp_path, role, edit, "Write", {"file_path": str(plan)}, tmp_path).returncode == code


@pytest.mark.parametrize("role", GUARDED)
def test_no_serena_writes_guard_denies_writes_and_passes_reads(tmp_path, role):
    serena = "pre-mcp__serena-no_serena_writes.py"
    repo = tmp_path / "repo"

    write = _guard(tmp_path, role, serena, "mcp__serena__replace_symbol_body", {"relative_path": "a.py"}, repo)
    rename = _guard(tmp_path, role, serena, "mcp__serena__rename_symbol", {"relative_path": "a.py"}, repo)
    read = _guard(tmp_path, role, serena, "mcp__serena__find_symbol", {"relative_path": "a.py"}, repo)

    assert (write.returncode, rename.returncode, read.returncode) == (2, 2, 0)


def test_package_data_ships_the_guard_scripts():
    data = tomllib.loads((ROLES.parents[2] / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]

    assert "**/*.py" in data["profiles"]
