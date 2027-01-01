"""A command reaches a Codex home on another disk as a copy that follows its command file."""

import errno
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import render
from tests.skill_copies import copied
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit

COMMAND = "---\ndescription: Deploy\n---\nGo.\n"


def _refuse_links(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    def refused(self: Path, target: Path) -> None:
        raise OSError(code, os.strerror(code), str(target), None, str(self))

    monkeypatch.setattr(Path, "hardlink_to", refused)


@pytest.fixture
def command(world: dict[str, Any]) -> Path:
    path = Path(world["bundle"], ".claude", "commands", "deploy.md")
    path.parent.mkdir(parents=True)
    path.write_text(COMMAND)
    return path


def _skill(home: Path | None) -> Path:
    assert home is not None
    return home / "skills" / "deploy" / "SKILL.md"


@pytest.mark.feature("codex-commands-across-disks")
def test_a_command_on_another_disk_is_copied(command: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_links(monkeypatch, errno.EXDEV)
    skill = _skill(render.render_codex("rb-role"))
    assert not skill.is_symlink() and not skill.samefile(command)
    assert skill.read_bytes() == command.read_bytes()


@pytest.mark.feature("codex-commands-across-disks")
def test_the_next_render_refreshes_the_copy_only_after_an_edit(command: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_links(monkeypatch, errno.EXDEV)
    render.render_codex("rb-role")
    assert render.render_codex("rb-role") is None
    command.write_text(COMMAND + "Then report.\n")
    assert _skill(render.render_codex("rb-role")).read_bytes() == command.read_bytes()
    assert render.render_codex("rb-role") is None


@pytest.mark.feature("codex-commands-across-disks")
def test_a_command_with_no_skill_of_its_own_renders_the_home_once(command: Path) -> None:
    command.with_name("bare.md").write_text("No frontmatter, so Codex refuses it.\n")
    command.with_name("role-skill.md").write_text(COMMAND)
    home = render.render_codex("rb-role")
    assert home is not None
    assert copied(home / "skills" / "role-skill") and not (home / "skills" / "bare").exists()
    assert (home / "skills" / "role-skill" / "SKILL.md").read_text() != COMMAND
    assert render.render_codex("rb-role") is None


@pytest.mark.feature("codex-commands-across-disks")
@pytest.mark.usefixtures("command")
@pytest.mark.parametrize("code", [errno.EPERM, errno.EMLINK, errno.ENOSPC])
def test_every_other_link_error_still_stops_the_render(code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse_links(monkeypatch, code)
    with pytest.raises(OSError) as stopped:
        render.render_codex("rb-role")
    assert stopped.value.errno == code


def _links_only(monkeypatch: pytest.MonkeyPatch) -> None:
    def link(skills: Path, commands: Path, *_: object) -> None:
        for command in commands.iterdir():
            (skills / command.stem).mkdir()
            (skills / command.stem / "SKILL.md").hardlink_to(command)

    monkeypatch.setattr(render, "_link_commands", link)


def _copies_only(monkeypatch: pytest.MonkeyPatch) -> None:
    def copy(skills: Path, commands: Path, *_: object) -> None:
        for command in commands.iterdir():
            (skills / command.stem).mkdir(exist_ok=True)
            (skills / command.stem / "SKILL.md").write_bytes(command.read_bytes())

    monkeypatch.setattr(render, "_link_commands", copy)


def _edit_unseen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render, "_commands_fresh", lambda *_: True)


@pytest.mark.feature("codex-commands-across-disks")
@pytest.mark.parametrize("fault", [_links_only, _copies_only, _edit_unseen])
def test_the_fresh_session_check_fails_on_each_fault(
    fault: Callable[[pytest.MonkeyPatch], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import codex_commands_across_disks
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["codex-commands-across-disks"] is codex_commands_across_disks.copied
    assert codex_commands_across_disks.copied()
    fault(monkeypatch)
    assert not codex_commands_across_disks.copied()
