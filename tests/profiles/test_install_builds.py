from argparse import Namespace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import reinstall
from scripts.profiles import render
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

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
