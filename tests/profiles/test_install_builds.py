import json
import os
import subprocess
from argparse import Namespace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall
from scripts.profiles import render
from scripts.swarm import brain_binding
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world
from tests.test_swarm_brain_binding import BOUND

pytestmark = pytest.mark.feature("install-profiles-once")


def _newest(name: str) -> Path:
    home = render.profile_dir(name)
    assert home is not None
    return home / "claude"


@pytest.mark.feature("install-profiles-once")
def test_unchanged_install_constructs_no_home(world: dict[str, Any]) -> None:
    render.render_claude("rb-role")
    before = render.profile_dir("rb-role")

    render.rerender("claude")

    assert render.profile_dir("rb-role") == before


@pytest.mark.feature("install-profiles-once")
def test_changed_home_is_built_once_before_its_live_notice(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import rules_refresh
    from scripts import deps_preflight

    install = world["install"]
    before = render.render_claude("rb-role")
    assert before is not None
    original = (before / "CLAUDE.md").read_text()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(before))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(install, "_refuse_inside_rendered_home", lambda: None)
    monkeypatch.setattr(install, "install_global", lambda args: None)
    monkeypatch.setattr(install, "_update_bashrc_block", lambda: None)
    monkeypatch.setattr(deps_preflight, "ensure", lambda **kwargs: None)
    monkeypatch.setattr(rules_refresh, "_collect_pending_sessions", lambda: ["live-install-session"])
    source = world["role"] / "CLAUDE.md"
    source.write_text("CHANGED PROFILE DOCUMENT\n")
    _commit(world["bundle"], "changed profile")
    constructed = Mock(wraps=render.homes.fresh)
    monkeypatch.setattr(render.homes, "fresh", constructed)

    def command(python: str, cwd: Path, name: str, *args: str) -> bool:
        if name == "init":
            install.cmd_init_unified(
                Namespace(profile="rb-role", defer_profile_render="--defer-profile-render" in args)
            )
        elif name == "refresh-rules":
            install._cmd_refresh_rules(Namespace(profile=None, clear=False, dry_run=False))
        return True

    monkeypatch.setattr(reinstall, "_install", command)

    assert reinstall.reinstall_once("python", Path.cwd(), True)

    assert constructed.call_count == 1
    assert (before / "CLAUDE.md").read_text() == original
    latest = _newest("rb-role")
    assert "CHANGED PROFILE DOCUMENT" in (latest / "CLAUDE.md").read_text()
    marker = rules_refresh._load_marker("rb-role")
    assert marker is not None
    assert marker["pending"] == ["live-install-session"]
    assert "CHANGED PROFILE DOCUMENT" in marker["payload"]


@pytest.mark.feature("install-profiles-once")
def test_unrelated_bundle_document_commit_keeps_home(world: dict[str, Any]) -> None:
    render.render_claude("rb-role")
    before = render.profile_dir("rb-role")
    (world["bundle"] / "unrelated.md").write_text("unrelated documentation\n")
    _commit(world["bundle"], "documentation only")

    render.rerender("claude")

    assert render.profile_dir("rb-role") == before


@pytest.mark.feature("install-profiles-once")
def test_renderer_code_change_rebuilds_home(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "renderer" / "render.py"
    source.parent.mkdir()
    source.write_text("RENDERER_VERSION = 1\n")
    monkeypatch.setattr(render, "__file__", str(source))
    render.render_claude("rb-role")
    before = render.profile_dir("rb-role")
    source.write_text("RENDERER_VERSION = 2\n")

    assert render.render_claude("rb-role") is not None
    assert render.profile_dir("rb-role") != before


@pytest.mark.parametrize("relative", ["profiles/rb-role/CLAUDE.md", ".claude/rules/bundle-rule.md"])
@pytest.mark.feature("install-profiles-once")
def test_changed_profile_source_rebuilds_home(world: dict[str, Any], relative: str) -> None:
    render.render_claude("rb-role")
    before = render.profile_dir("rb-role")
    (world["bundle"] / relative).write_text("CHANGED RELEVANT SOURCE\n")
    _commit(world["bundle"], "relevant source")

    render.rerender("claude")

    latest = _newest("rb-role")
    assert latest.parent != before
    assert "CHANGED RELEVANT SOURCE" in (latest / "CLAUDE.md").read_text()


def _swarm_start(target: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The home a swarm seat starts in: rendered with the brain binding only a swarm launch carries."""
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(BOUND))
    render.render(target, "rb-role", isolate=target == "codex")
    home = render.profile_dir("rb-role")
    monkeypatch.delenv(brain_binding.VARIABLE)
    assert home is not None
    return home


def _built(monkeypatch: pytest.MonkeyPatch) -> Mock:
    constructed = Mock(wraps=render.homes.fresh)
    monkeypatch.setattr(render.homes, "fresh", constructed)
    return constructed


@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.feature("install-profiles-once")
def test_a_swarm_start_and_an_install_keep_each_others_home(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    render.render(target, "rb-role")
    plain = render.profile_dir("rb-role")
    swarm = _swarm_start(target, monkeypatch)
    constructed = _built(monkeypatch)

    render.rerender(target)

    assert constructed.call_count == 0
    assert render.profile_dir("rb-role") == plain != swarm
    assert _swarm_start(target, monkeypatch) == swarm
    assert constructed.call_count == 0


@pytest.mark.feature("install-profiles-once")
def test_a_changed_source_builds_the_swarm_home_again_with_its_brain(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    render.render_claude("rb-role")
    swarm = _swarm_start("claude", monkeypatch)
    (world["role"] / "CLAUDE.md").write_text("CHANGED RELEVANT SOURCE\n")
    _commit(world["bundle"], "relevant source")
    constructed = _built(monkeypatch)

    render.rerender("claude")

    assert constructed.call_count == 2
    assert brain_binding.VARIABLE not in os.environ
    plain = json.loads((_newest("rb-role") / ".claude.json").read_text())["mcpServers"]
    assert "agentibrain" not in plain
    latest = _swarm_start("claude", monkeypatch)
    assert constructed.call_count == 2
    assert latest != swarm
    assert "CHANGED RELEVANT SOURCE" in (latest / "claude" / "CLAUDE.md").read_text()
    managed = json.loads((latest / "claude" / ".claude.json").read_text())["mcpServers"]
    assert managed["agentibrain"]["url"] == BOUND["mcp"]


@pytest.mark.feature("install-profiles-once")
def test_an_install_from_a_swarm_session_leaves_the_plain_home_without_its_brain(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    render.render_claude("rb-role")
    plain = render.profile_dir("rb-role")
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(BOUND))

    render.rerender("claude")

    assert json.loads(os.environ[brain_binding.VARIABLE]) == BOUND
    monkeypatch.delenv(brain_binding.VARIABLE)
    assert render.profile_dir("rb-role") == plain


@pytest.mark.feature("install-profiles-once")
def test_a_host_of_swarm_seats_alone_gets_no_plain_home(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    _swarm_start("claude", monkeypatch)
    (world["role"] / "CLAUDE.md").write_text("CHANGED RELEVANT SOURCE\n")
    _commit(world["bundle"], "relevant source")
    constructed = _built(monkeypatch)

    assert render.rerender("claude") == ["rb-role@swarm-brain"]

    assert constructed.call_count == 1
    named = render.rendered_root() / "rb-role"
    assert named.resolve() == _swarm_start("claude", monkeypatch)
    assert constructed.call_count == 1


@pytest.mark.feature("install-profiles-once")
def test_a_swarm_home_whose_brain_cannot_be_read_is_kept(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    render.render_claude("rb-role")
    swarm = _swarm_start("claude", monkeypatch)
    (swarm / "claude" / render.STAMP).unlink()

    assert render.rerender("claude") == []

    assert (
        "rb-role@swarm-brain kept as it was: the brain it was rendered with cannot be read" in capsys.readouterr().out
    )
    assert swarm.is_dir()


@pytest.mark.feature("install-profiles-once")
def test_a_changed_document_is_told_to_each_seat_from_its_own_home(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import rules_refresh
    from scripts import mcp_daemon
    from scripts.targets import claude_target

    render.render_claude("rb-role")
    plain, swarm = render.profile_dir("rb-role"), _swarm_start("claude", monkeypatch)
    assert plain is not None
    monkeypatch.setattr(mcp_daemon, "reload", lambda: False)
    monkeypatch.setattr(rules_refresh, "_collect_pending_sessions", lambda: ["live-install-session"])
    (world["role"] / "CLAUDE.md").write_text("CHANGED PROFILE DOCUMENT\n")
    _commit(world["bundle"], "changed profile")

    claude_target.refresh_every_home("rb-other")

    for home, seat in ((plain, "rb-role"), (swarm, "rb-role@swarm-brain")):
        assert rules_refresh.profile_home(home / "claude") == seat
        latest = rules_refresh.current_home(home / "claude")
        assert latest.resolve() != (home / "claude").resolve()
        assert rules_refresh.home_profile(latest) == seat
        marker = rules_refresh._load_marker(seat)
        assert marker is not None
        assert (marker["home"], marker["pending"]) == (seat, ["live-install-session"])
        assert "CHANGED PROFILE DOCUMENT" in marker["payload"]


@pytest.mark.feature("install-profiles-once")
def test_a_rollout_of_either_home_is_found_from_both(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    render.render("codex", "rb-role")
    plain = render.profile_dir("rb-role")
    swarm = _swarm_start("codex", monkeypatch)
    assert plain is not None
    for home, conversation in ((plain, "plain-talk"), (swarm, "swarm-talk")):
        folder = home / "codex" / "sessions" / "2026"
        if folder.parent.is_symlink():
            folder.parent.unlink()
        folder.mkdir(parents=True)
        (folder / f"rollout-1-{conversation}.jsonl").write_text("{}\n")

    found = [render.has_codex_rollout("rb-role", (), name) for name in ("plain-talk", "swarm-talk")]
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(BOUND))
    found += [render.has_codex_rollout("rb-role", (), name) for name in ("plain-talk", "swarm-talk")]

    assert found == [True] * 4


def _tools(root: Path, name: str) -> Path:
    """An installed command in a tools folder of its own, linked the way an install links it."""
    folder = root / name / "bin"
    folder.mkdir(parents=True)
    python = folder / "python"
    python.write_text(f'#!/bin/sh\necho {name} "$@"\n')
    python.chmod(0o755)
    (folder / "agentihooks").touch()
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(folder / "agentihooks")
    return python


@pytest.mark.feature("install-profiles-once")
def test_a_new_tools_folder_keeps_the_home_and_its_browser_starts_from_it(
    world: dict[str, Any], tmp_path: Path
) -> None:
    role = world["bundle"] / "profiles" / "qa"
    role.mkdir()
    (role / "profile.yml").write_text("name: qa\n")
    _commit(world["bundle"], "a role with the browser")
    _tools(tmp_path, "tools-first")
    render.render_claude("qa")
    before = render.profile_dir("qa")
    _tools(tmp_path, "tools second")

    render.rerender("claude")

    assert render.profile_dir("qa") == before
    server = json.loads((_newest("qa") / ".claude.json").read_text())["mcpServers"]["playwright-cmd"]
    started = subprocess.run([server["command"], *server["args"]], capture_output=True, text=True, check=True)
    assert started.stdout.split() == ["tools", "second", "-I", "-m", "scripts.profiles.browser"]
