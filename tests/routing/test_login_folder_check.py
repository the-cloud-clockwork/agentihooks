"""What the fresh session check login-folder-current reads in a slot folder."""

import argparse
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks import config
from scripts import install
from scripts import master_claude_login as login
from scripts.profiles import binding, render
from scripts.routing import login_folder_check, slot_text

FILES = ("CLAUDE.md", "settings.json", "keybindings.json")
FOLDERS = ("rules", "commands", "agents", "hooks")
ENTRIES = ("skills", "plugins")


def _source(root: Path) -> Path:
    root.mkdir(parents=True)
    for name in FILES:
        (root / name).write_text(name)
    for name in (*FOLDERS, *ENTRIES):
        (root / name / "one").mkdir(parents=True)
        (root / name / "one" / "text.md").write_text(name)
    return root


def _slot(source: Path, home: Path) -> Path:
    home.mkdir(parents=True)
    for name in (*FILES, *FOLDERS):
        (home / name).symlink_to(source / name)
    for name in ENTRIES:
        (home / name).mkdir()
        (home / name / "one").symlink_to(source / name / "one")
    (home / ".claude.json").write_text("{}")
    return home


@pytest.fixture
def main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(render, "rendered_root", lambda: tmp_path / "ah" / "profiles")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "operator"))
    for name in ("CLAUDE_CODE_HOME_DIR", "AGENTIHOOKS_CLAUDE_HOME"):
        monkeypatch.delenv(name, raising=False)
    return _source(tmp_path / "operator" / ".claude")


def _environ(home: Path, name: str = "quick-abc-master") -> dict[str, str]:
    return {"CLAUDE_CONFIG_DIR": str(home), "AGENTIHOOKS_AGENT_NAME": name}


@pytest.fixture
def slot(main: Path, tmp_path: Path) -> Path:
    return _slot(main, tmp_path / "ah" / "claude-ai" / "quick_abc_master" / "claude")


@pytest.mark.feature("login-folder-current")
def test_a_linked_folder_serves_its_source(slot: Path) -> None:
    (slot / "skills" / "synced").mkdir()
    (slot / "plugins" / "synced").mkdir()
    assert login_folder_check.differences(_environ(slot)) == []


def _copied_text(home: Path) -> None:
    (home / "CLAUDE.md").unlink()
    (home / "CLAUDE.md").write_text("CLAUDE.md")


def _copied_settings(home: Path) -> None:
    (home / "settings.json").unlink()
    (home / "settings.json").write_text("settings.json")


def _copied_rules(home: Path) -> None:
    (home / "rules").unlink()
    shutil.copytree(home / "commands", home / "rules")


def _missing_agents(home: Path) -> None:
    (home / "agents").unlink()


def _stale_styles(home: Path) -> None:
    (home / "output-styles").mkdir()


def _copied_skill(home: Path) -> None:
    (home / "skills" / "one").unlink()
    (home / "skills" / "one").mkdir()


def _own_skill(home: Path) -> None:
    (home / "skills" / "two").mkdir()


def _own_plugin(home: Path) -> None:
    (home / "plugins" / "two").mkdir()


def _no_plugins(home: Path) -> None:
    shutil.rmtree(home / "plugins")


@pytest.mark.feature("login-folder-current")
@pytest.mark.parametrize(
    ("fault", "named"),
    [
        (_copied_text, "CLAUDE.md"),
        (_copied_settings, "settings.json"),
        (_copied_rules, "rules"),
        (_missing_agents, "agents"),
        (_stale_styles, "output-styles"),
        (_copied_skill, "skills/one"),
        (_own_skill, "skills/two"),
        (_own_plugin, "plugins/two"),
        (_no_plugins, "plugins/one"),
    ],
)
def test_an_entry_that_is_not_the_one_of_the_source_is_named(
    slot: Path, fault: Callable[[Path], None], named: str
) -> None:
    fault(slot)
    assert login_folder_check.differences(_environ(slot)) == [named]


@pytest.mark.feature("login-folder-current")
def test_a_skill_added_to_the_source_after_the_launch_is_named(slot: Path, main: Path) -> None:
    (main / "skills" / "new").mkdir()
    assert login_folder_check.differences(_environ(slot)) == ["skills/new"]


@pytest.mark.feature("login-folder-current")
def test_a_session_in_the_slot_folder_of_another_agent_is_named(slot: Path) -> None:
    assert login_folder_check.differences(_environ(slot, "quick-abc-eng-1")) == ["the folder of quick_abc_master"]


@pytest.mark.feature("login-folder-current")
def test_a_slot_that_links_to_another_slot_differs(slot: Path, tmp_path: Path) -> None:
    second = _source(tmp_path / "ah" / "claude-ai" / "other" / "claude")
    home = _slot(second, tmp_path / "ah" / "claude-ai" / "s_2" / "claude")
    assert "CLAUDE.md" in login_folder_check.differences(_environ(home, "s-2"))


@pytest.mark.feature("login-folder-current")
def test_a_slot_of_a_profile_launch_is_held_against_its_render(main: Path, tmp_path: Path) -> None:
    profile = _source(tmp_path / "ah" / "profiles" / ".homes" / "planner" / "abc-1" / "claude")
    home = _slot(profile, tmp_path / "ah" / "claude-ai" / "s_3" / "claude")
    assert login_folder_check.differences(_environ(home, "s-3")) == []


@pytest.mark.feature("login-folder-current")
def test_a_session_outside_the_slot_folders_has_nothing_to_differ(main: Path, tmp_path: Path) -> None:
    assert login_folder_check.differences({}) == []
    assert login_folder_check.differences(_environ(tmp_path / "ah" / "profiles" / "planner" / "claude")) == []


@pytest.fixture
def rendered(main: Path, tmp_path: Path) -> Path:
    homes = tmp_path / "ah" / "profiles" / ".homes" / "master"
    home = _source(homes / "abc-1" / "claude")
    (homes / "current").symlink_to("abc-1")
    (home / "settings.json").write_text('{"model": "opus", "env": {"A": "1"}}')
    (home / binding.FILE).write_text('{"profile": "master"}')
    (home / "doctrine").mkdir()
    (home / "doctrine" / "one.md").write_text("doctrine")
    return home


@pytest.fixture(params=[1, 2])
def master_slot(rendered: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(login.SLOT_ENV, str(request.param))
    return login.build(rendered)


@pytest.mark.feature("login-folder-current")
def test_a_master_slot_with_the_text_of_its_render_passes(master_slot: Path, rendered: Path) -> None:
    shutil.rmtree(master_slot / "skills" / "one")
    (master_slot / "skills" / "one").symlink_to(rendered / "skills" / "one")
    assert login_folder_check.differences(_environ(master_slot)) == []


@pytest.mark.feature("login-folder-current")
def test_what_a_master_session_and_its_account_write_is_never_compared(master_slot: Path) -> None:
    (master_slot / login.CREDENTIALS).write_text("login")
    (master_slot / login.CONFIG).write_text('{"oauthAccount": {}}')
    (master_slot / "settings.json").write_text('{"env": {"A": "1"}, "modelSettings": {"a": 1}, "model": "opus"}')
    for name in ("backups", "projects", "skills/synced", "plugins/synced", "skills/one/__pycache__"):
        (master_slot / name).mkdir()
        (master_slot / name / "own").write_text("own")
    assert login_folder_check.differences(_environ(master_slot)) == []


def _old_text(home: Path) -> None:
    (home / "CLAUDE.md").write_text("old")


def _no_text(home: Path) -> None:
    (home / "CLAUDE.md").unlink()


def _old_rule(home: Path) -> None:
    (home / "rules" / "one" / "text.md").write_text("old")


def _no_agents(home: Path) -> None:
    shutil.rmtree(home / "agents")


def _no_doctrine(home: Path) -> None:
    shutil.rmtree(home / "doctrine")


def _old_settings(home: Path) -> None:
    (home / "settings.json").write_text('{"model": "opus", "env": {"A": "2"}}')


def _old_skill(home: Path) -> None:
    (home / "skills" / "one" / "text.md").write_text("old")


def _no_skill(home: Path) -> None:
    shutil.rmtree(home / "skills" / "one")


def _dead_skill_link(home: Path) -> None:
    (home / "skills" / "two").symlink_to(home / "gone")


@pytest.mark.feature("login-folder-current")
@pytest.mark.parametrize(
    ("fault", "named"),
    [
        (_old_text, "CLAUDE.md"),
        (_no_text, "CLAUDE.md"),
        (_old_settings, "settings.json"),
        (_old_rule, "rules"),
        (_no_agents, "agents"),
        (_stale_styles, "output-styles"),
        (_no_doctrine, "doctrine"),
        (_old_skill, "skills/one"),
        (_no_skill, "skills/one"),
        (_own_skill, "skills/two"),
        (_dead_skill_link, "skills/two"),
        (_own_plugin, "plugins/two"),
    ],
)
def test_an_entry_of_a_master_slot_that_differs_from_its_render_is_named(
    master_slot: Path, fault: Callable[[Path], None], named: str
) -> None:
    fault(master_slot)
    assert login_folder_check.differences(_environ(master_slot)) == [named]


@pytest.mark.feature("login-folder-current")
def test_a_master_slot_is_held_against_the_newest_render_of_its_profile(master_slot: Path, rendered: Path) -> None:
    newer = rendered.parent.parent / "abc-2"
    shutil.copytree(rendered.parent, newer)
    (newer / "claude" / "CLAUDE.md").write_text("new")
    current = newer.parent / "current"
    current.unlink()
    current.symlink_to("abc-2")
    assert login_folder_check.differences(_environ(master_slot)) == ["CLAUDE.md"]


@pytest.mark.feature("login-folder-current")
def test_a_master_slot_whose_render_is_gone_is_named(master_slot: Path, rendered: Path) -> None:
    shutil.rmtree(rendered.parent.parent)
    assert login_folder_check.differences(_environ(master_slot)) == ["the render of the profile master is gone"]


@pytest.mark.feature("login-folder-current")
def test_a_master_slot_with_no_profile_is_held_against_the_main_folder(main: Path) -> None:
    home = login.build(main)
    assert login_folder_check.differences(_environ(home)) == []
    (main / "CLAUDE.md").write_text("new")
    assert login_folder_check.differences(_environ(home)) == ["CLAUDE.md"]


@pytest.mark.feature("login-folder-current")
def test_the_check_prints_the_names_of_a_master_slot_and_no_content(
    master_slot: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (master_slot / login.CREDENTIALS).write_text("login")
    _old_text(master_slot)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(master_slot))
    assert login_folder_check.main() == 1
    assert capsys.readouterr().out == "CLAUDE.md\n"


@pytest.mark.feature("login-folder-current")
def test_a_refresh_swaps_the_named_entries_whatever_kind_they_are_and_leaves_the_rest(tmp_path: Path) -> None:
    home, source = _source(tmp_path / "home"), _source(tmp_path / "source")
    for name in ("agents", "keybindings.json"):
        (source / name).rename(tmp_path / name)
        (source / name).symlink_to(tmp_path / name)
    (home / "rules" / "one" / "text.md").write_text("old")
    shutil.rmtree(home / "commands")
    (home / "commands").symlink_to(tmp_path / "gone")
    (source / "CLAUDE.md").unlink()
    (home / "skills" / "one" / "text.md").write_text("own")
    swapped = ["CLAUDE.md", "keybindings.json", "rules", "commands", "agents", "themes"]
    (tmp_path / "staging").mkdir()
    slot_text.refresh(home, source, tmp_path / "staging", swapped)
    assert slot_text.stale(home, source) == ["skills/one"]
    assert not (home / "CLAUDE.md").exists()
    assert (home / "agents").readlink() == tmp_path / "agents"
    assert not (home / "commands").is_symlink()
    assert not (tmp_path / "staging").exists()


@pytest.mark.feature("login-folder-current")
def test_init_refuses_inside_a_login_folder_whose_links_lead_into_the_main_folder(
    slot: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(install, "AGENTIHOOKS_STATE_DIR", tmp_path / "ah")
    monkeypatch.setattr(install, "install_global", lambda args: pytest.fail("init ran inside a login folder"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(slot))
    for name in ("AGENTIHOOKS_PROFILE", "AGENTIHOOKS_SWARM"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as refused:
        install.cmd_init_unified(argparse.Namespace())
    assert refused.value.code == 1
    assert "CLAUDE_CONFIG_DIR, CODEX_HOME and COPILOT_HOME unset." in capsys.readouterr().err
