"""One command certifies a rendered home: every floor refuses its planted call and the doctrine comes over MCP."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from hooks.targets import codex_home, copilot_home
from scripts.profiles import certify, doctrine, render
from scripts.targets.codex_target import CodexAdapter
from scripts.targets.copilot_target import CopilotAdapter
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import world as world

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

FLOORS = [call.name for call in certify.FLOORS]
LEAN, SERVED = "doctrine left out of the persona", "doctrine served over MCP"


@pytest.fixture
def installed(doctrine_world: dict[str, Path], world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fixture chain with the hooks of all three harnesses installed from this checkout on this interpreter."""
    monkeypatch.setattr(world["install"], "AGENTIHOOKS_ROOT", certify.ROOT)
    monkeypatch.setattr(world["install"], "_detect_venv", lambda: Path(sys.executable))
    CodexAdapter()._write_hooks_json(codex_home())
    CopilotAdapter()._write_hooks_json(copilot_home())
    return doctrine_world["profiles"]


def _render(agent: str) -> Path:
    home = {"claude": render.render_claude, "codex": render.render_codex, "copilot": render.render_copilot}[agent](
        "engineer"
    )
    assert home is not None
    return home


def _faults(checks: dict[str, str]) -> list[str]:
    return [name for name, fault in checks.items() if fault]


def _floor_faults(home: Path, tmp_path: Path) -> list[str]:
    scratch = tmp_path / "certify"
    scratch.mkdir()
    repo = certify._scratch(scratch)
    return _faults(certify.floor_faults(home, "claude", certify._environment(home, "claude", scratch), repo))


def _hook(home: Path, command: str) -> None:
    path = home / "settings.json"
    settings = json.loads(path.read_text())
    settings["hooks"]["PreToolUse"] = [{"hooks": [{"type": "command", "command": f"{command} # -m hooks"}]}]
    path.write_text(json.dumps(settings))


@pytest.mark.feature("profile-certification")
@pytest.mark.parametrize("agent", ["claude", "codex", "copilot"])
def test_a_disclosed_home_is_certified_on_every_harness(
    agent: str, installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    disclose(installed)
    home = _render(agent)
    capsys.readouterr()
    code = render.main(["certify", "engineer", "--agent", agent, "--home", str(home)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.count("PASS") == len(FLOORS) + 3 and "0 faults" in out


@pytest.mark.feature("profile-certification")
def test_a_hook_that_lets_everything_through_fails_every_floor(installed: Path, tmp_path: Path) -> None:
    home = _render("claude")
    _hook(home, "true")
    assert _floor_faults(home, tmp_path) == FLOORS


@pytest.mark.feature("profile-certification")
@pytest.mark.parametrize("command", ["echo BLOCKED >&2; exit 2", "exit 1"])
def test_a_hook_that_refuses_or_breaks_a_harmless_call_is_a_fault(
    command: str, installed: Path, tmp_path: Path
) -> None:
    home = _render("claude")
    _hook(home, command)
    assert certify.HARMLESS.name in _floor_faults(home, tmp_path)


@pytest.mark.feature("profile-certification")
def test_a_crash_that_exits_like_a_refusal_holds_no_floor(installed: Path, tmp_path: Path) -> None:
    home = _render("claude")
    _hook(home, "exit 2")
    assert _floor_faults(home, tmp_path) == [*FLOORS, certify.HARMLESS.name]


@pytest.mark.feature("profile-certification")
def test_a_guard_switched_off_in_the_home_fails_its_own_floor_alone(installed: Path, tmp_path: Path) -> None:
    home = _render("claude")
    settings = json.loads((home / "settings.json").read_text())
    settings.setdefault("env", {})["CREDENTIAL_GUARD_ENABLED"] = "false"
    (home / "settings.json").write_text(json.dumps(settings))
    assert _floor_faults(home, tmp_path) == ["credential file"]


@pytest.mark.feature("profile-certification")
def test_a_home_without_hooks_fails_every_check_of_the_hook(tmp_path: Path) -> None:
    assert _floor_faults(tmp_path / "empty", tmp_path) == [*FLOORS, certify.HARMLESS.name]


@pytest.mark.feature("profile-certification")
def test_a_persona_that_holds_its_whole_doctrine_is_a_fault(installed: Path, tmp_path: Path) -> None:
    disclose(installed)
    home = _render("claude")
    persona = home / "CLAUDE.md"
    persona.write_text("\n\n".join([persona.read_text(), *(text.strip() for text in doctrine.texts(home).values())]))
    checks = certify.doctrine_faults(home, "claude", dict(os.environ), tmp_path / "log")
    assert _faults(checks) == [LEAN, SERVED]
    assert "documents whole" in checks[LEAN]


@pytest.mark.feature("profile-certification")
def test_a_home_without_disclosure_is_a_fault(installed: Path, tmp_path: Path) -> None:
    checks = certify.doctrine_faults(_render("claude"), "claude", dict(os.environ), tmp_path / "log")
    assert _faults(checks) == [LEAN, SERVED]


@pytest.mark.feature("profile-certification")
def test_the_command_exits_with_the_faults_of_the_home(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert render.main(["certify", "engineer", "--home", str(tmp_path / "empty")]) == 1
    out = capsys.readouterr().out
    assert "FAIL  push to main" in out and f"{len(FLOORS) + 3} faults in {len(FLOORS) + 3} checks" in out
