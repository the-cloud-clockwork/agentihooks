"""A global install of a disclosed chain writes the compiled output into each harness's own home, and takes it back."""

import argparse
import json
import signal
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import herdr_setup
from scripts.profiles import bundles
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.skill_copies import copied
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

TARGETS = ("claude", "codex", "copilot")
PERSONAS = {
    "claude": ".claude/CLAUDE.md",
    "codex": ".codex/AGENTS.md",
    "copilot": ".copilot/copilot-instructions.md",
}
SKILLS = {"claude": ".claude/skills", "codex": ".agents/skills", "copilot": ".agents/skills"}
FRONT = ("eng-skill", "swarm-engineer")


@pytest.fixture
def machine(doctrine_world: dict[str, Path], world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Any:
    """The installer over the fixture bundle, without the steps that reach the network or a running service."""
    install = world["install"]
    monkeypatch.setattr(install, "_install_cli_tool", lambda *_a, **_k: None)
    monkeypatch.setattr(install, "_uninstall_cli_tool", lambda *_a, **_k: None)
    monkeypatch.setattr(install, "_ensure_mcp_daemon", lambda *_a, **_k: None)
    monkeypatch.setattr(install, "_resolve_hooks_python", lambda *_a, **_k: Path(sys.executable))
    for name in ("role-skill", "other-skill", "bundle-skill"):
        (Path.home() / ".agents" / "skills" / name).rmdir()
    return install


def _install(machine: Any, target: str, profile: str = "engineer") -> None:
    machine.install_global(argparse.Namespace(profile=profile, settings_profile="", install_target=target))


def _uninstall(machine: Any) -> None:
    machine.uninstall_global(argparse.Namespace(yes=True))


def _persona(target: str) -> Path:
    return Path.home() / PERSONAS[target]


def _skills(target: str) -> Path:
    return Path.home() / SKILLS[target]


def _undisclose(world: dict[str, Path]) -> None:
    for name in ("dc-base", "engineer"):
        manifest = world["profiles"] / name / "profile.yml"
        manifest.write_text(manifest.read_text().partition("disclosure:")[0])
    _commit(world["bundle"], "inline again")


@pytest.mark.feature("profile-native-install-inline")
@pytest.mark.parametrize("target", TARGETS)
def test_an_inline_chain_installs_copies_and_whole_manifestos(machine: Any, target: str) -> None:
    _install(machine, target)

    persona = _persona(target).read_text()
    assert all(marker in persona for marker in ("INTRO MARKER", "TWO MARKER", "FIVE MARKER", "FLEET MARKER"))
    assert "# Doctrine on demand" not in persona
    assert all(copied(_skills(target) / name) for name in (*FRONT, "pkg-skill", "bundle-skill"))
    assert not (_persona(target).parent / "doctrine").exists()
    if target == "claude":
        assert (Path.home() / ".claude" / "rules" / "python-files.md").is_file()


@pytest.mark.feature("skill-sync-cache")
@pytest.mark.parametrize("disclosed", [True, False])
@pytest.mark.parametrize("target", TARGETS)
def test_an_install_takes_back_the_links_of_earlier_versions_and_their_dead_records(
    machine: Any, doctrine_world: dict[str, Path], tmp_path: Path, target: str, disclosed: bool
) -> None:
    source = _write(tmp_path / "role" / "swarm-old" / "SKILL.md", "OLD\n").parent
    link = _skills(target) / "swarm-old"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(source)
    for path in (link, tmp_path / "ended-home" / "skills" / "swarm-old"):
        machine._state_record_link(path, source, "skills")
    if disclosed:
        disclose(doctrine_world["profiles"])

    _install(machine, target)

    assert not link.is_symlink() and (source / "SKILL.md").is_file()
    assert not [row for row in machine._state_links().values() if row["kind"] == "skills"]


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_a_disclosed_chain_installs_its_compiled_output(
    machine: Any, doctrine_world: dict[str, Path], target: str
) -> None:
    from scripts.profiles import doctrine

    disclose(doctrine_world["profiles"])
    _install(machine, target)

    home, persona = _persona(target).parent, _persona(target).read_text()
    for marker in ("SECURITY FLOOR MARKER", "FIVE MARKER", "PACKAGE ROLE MARKER"):
        assert persona.count(marker) == 1
    assert not [m for m in ("INTRO MARKER", "TWO MARKER", "FLEET MARKER", "PACKAGE RULE MARKER") if m in persona]
    assert "doctrine://<row>" in persona and "read resource" in persona
    assert doctrine.read(home, "ci#2.1").startswith("## 2.1 Fast Lane")
    assert doctrine.record(home)["home"] == str(home)
    skills = _skills(target)
    assert sorted(path.parent.name for path in skills.glob("*/SKILL.md")) == list(FRONT)
    assert not [path.name for path in skills.iterdir() if path.is_symlink()]
    assert (skills / "pkg-skill" / "scripts" / "run.sh").is_file()
    if target == "claude":
        assert "PYTHON RULE MARKER" not in persona
        rules = list((home / "rules").glob("*.md"))
        assert [rule.name for rule in rules] == ["python-files.md"]
        assert "PYTHON RULE MARKER" in rules[0].read_text()
    if target == "codex":
        assert len(_persona(target).read_bytes()) < 32_768
        assert "project_doc_max_bytes" not in tomllib.loads((home / "config.toml").read_text())


@pytest.mark.feature("codex-start-file-limit-owner")
@pytest.mark.parametrize("disclosed", [False, True])
@pytest.mark.parametrize("his", [None, 65_536, 200_000])
def test_an_install_and_an_uninstall_keep_the_limit_the_operator_set(
    machine: Any, doctrine_world: dict[str, Path], his: int | None, disclosed: bool
) -> None:
    if disclosed:
        disclose(doctrine_world["profiles"])
    config = Path.home() / ".codex" / "config.toml"
    if his is not None:
        config.write_text(f"project_doc_max_bytes = {his}\n{config.read_text()}")

    def limit() -> int | None:
        return tomllib.loads(config.read_text()).get("project_doc_max_bytes")

    for _ in range(2):
        _install(machine, "codex")
        found = limit()
        if disclosed or his is not None:
            assert found == his
        else:
            assert found is not None and found >= 65_536
    _uninstall(machine)
    assert limit() == his


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_an_inline_install_migrates_only_its_recorded_links(
    machine: Any, doctrine_world: dict[str, Path], tmp_path: Path, target: str
) -> None:
    skills = _skills(target)
    skills.mkdir(parents=True, exist_ok=True)
    mine = tmp_path / "mine"
    _write(mine / "SKILL.md", "MINE\n")
    (skills / "eng-skill").symlink_to(mine)
    _install(machine, target)
    (skills / "eng-skill").unlink()
    (skills / "eng-skill").symlink_to(mine)
    _write(skills / "personal" / "SKILL.md", "PERSONAL\n")

    disclose(doctrine_world["profiles"])
    _install(machine, target)

    assert (skills / "eng-skill").readlink() == mine
    assert (skills / "personal" / "SKILL.md").read_text() == "PERSONAL\n"
    assert (skills / "swarm-engineer").is_dir() and not (skills / "swarm-engineer").is_symlink()
    assert (mine / "SKILL.md").read_text() == "MINE\n"


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_removing_the_key_returns_to_the_inline_install(
    machine: Any, doctrine_world: dict[str, Path], target: str
) -> None:
    _install(machine, target)
    before = _persona(target).read_bytes()
    disclose(doctrine_world["profiles"])
    _install(machine, target)
    _undisclose(doctrine_world)
    _install(machine, target)

    assert _persona(target).read_bytes().rstrip() == before.rstrip()
    assert not (_persona(target).parent / "doctrine").exists()
    assert all(copied(_skills(target) / name) for name in (*FRONT, "pkg-skill", "bundle-skill"))


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_a_chain_that_does_not_compile_leaves_the_last_good_home(
    machine: Any, doctrine_world: dict[str, Path], target: str
) -> None:
    from scripts.profiles import doctrine

    disclose(doctrine_world["profiles"])
    _install(machine, target)
    home = _persona(target).parent
    files = {path: path.read_bytes() for path in home.rglob("*") if path.is_file()}
    manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace("skills: [", "start: [shared/gone]\n  skills: ["))

    with pytest.raises(SystemExit):
        _install(machine, target)

    assert {path: path.read_bytes() for path in home.rglob("*") if path.is_file()} == files
    assert doctrine.read(home, "ci#2.1").startswith("## 2.1 Fast Lane")


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_a_persona_that_cannot_be_written_leaves_the_last_good_home(
    machine: Any, doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from scripts.profiles import doctrine
    from scripts.targets import get_adapter

    disclose(doctrine_world["profiles"])
    _install(machine, target)
    home = _persona(target).parent
    persona = _persona(target).read_bytes()
    manifesto = doctrine_world["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    manifesto.write_text(manifesto.read_text().replace("TWO ONE MARKER", "CHANGED MARKER"))
    skill = doctrine_world["profiles"] / "engineer" / ".claude" / "skills" / "eng-skill" / "SKILL.md"
    before = skill.read_text()
    skill.write_text(before + "CHANGED SKILL\n")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(type(get_adapter(target)), "write_instructions", fail)
    with pytest.raises(OSError, match="disk full"):
        _install(machine, target)

    assert "TWO ONE MARKER" in doctrine.read(home, "ci#2.1")
    assert _persona(target).read_bytes() == persona
    assert (_skills(target) / "eng-skill" / "SKILL.md").read_text() == before
    assert not list(home.glob(".agentihooks-stage-*")) and not list(_skills(target).glob(".agentihooks-stage-*"))


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_a_failed_first_switch_leaves_the_inline_home_with_its_rules(
    machine: Any, doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from scripts.targets import get_adapter

    rules = Path.home() / ".claude" / "rules"
    _write(rules / "mine.md", "MY OWN RULE\n")

    def home() -> tuple[bytes, dict[str, str], dict[str, bool]]:
        skills = {path.name: path.is_symlink() for path in _skills(target).iterdir()}
        return _persona(target).read_bytes(), {path.name: path.read_text() for path in rules.glob("*.md")}, skills

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    _install(machine, target)
    inline = home()
    assert target != "claude" or "python-files.md" in inline[1]
    disclose(doctrine_world["profiles"])

    with monkeypatch.context() as broken, pytest.raises(OSError, match="disk full"):
        broken.setattr(type(get_adapter(target)), "write_instructions", fail)
        _install(machine, target)

    assert home() == inline
    assert not (_persona(target).parent / "doctrine").exists()

    _install(machine, target)
    expected = {"mine.md": "MY OWN RULE\n"}
    if target == "claude":
        expected["python-files.md"] = inline[1]["python-files.md"]
    assert home()[1] == expected

    _undisclose(doctrine_world)
    _install(machine, target)
    assert home()[1] == inline[1]


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_a_failed_return_to_the_inline_install_keeps_the_doctrine(
    machine: Any, doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    from scripts.profiles import doctrine
    from scripts.targets import get_adapter

    disclose(doctrine_world["profiles"])
    _install(machine, target)
    persona = _persona(target).read_bytes()
    _undisclose(doctrine_world)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(type(get_adapter(target)), "install_persona", fail)
    with pytest.raises(OSError, match="disk full"):
        _install(machine, target)

    assert "TWO ONE MARKER" in doctrine.read(_persona(target).parent, "ci#2.1")
    assert _persona(target).read_bytes() == persona


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_an_unmanaged_doctrine_folder_refuses_the_install_before_it_writes(
    machine: Any, doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str], target: str
) -> None:
    notes = _write(_persona(target).parent / "doctrine" / "notes.md", "MY NOTES\n")
    disclose(doctrine_world["profiles"])

    with pytest.raises(SystemExit):
        _install(machine, target)

    assert f"{notes.parent} exists and agentihooks did not write it" in capsys.readouterr().err
    assert [path.name for path in notes.parent.iterdir()] == ["notes.md"]
    assert not _persona(target).exists()


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("target", TARGETS)
def test_uninstall_takes_the_compiled_output_and_leaves_the_operator_files(
    machine: Any, doctrine_world: dict[str, Path], target: str
) -> None:
    skills = _skills(target)
    _write(skills / "personal" / "SKILL.md", "PERSONAL\n")
    if target == "claude":
        _write(_persona(target), "MY OWN PERSONA\n")
    disclose(doctrine_world["profiles"])
    _install(machine, target)

    _uninstall(machine)

    assert [path.name for path in skills.iterdir() if path.is_dir()] == ["personal"]
    assert target == "claude" or (skills / "stray.md").read_text() == "not a skill\n"
    assert (skills / "personal" / "SKILL.md").read_text() == "PERSONAL\n"
    assert not (_persona(target).parent / "doctrine").exists()
    if target == "claude":
        assert _persona(target).read_text() == "MY OWN PERSONA\n"
    else:
        assert not _persona(target).exists()
    links = json.loads(machine.STATE_JSON.read_text()).get("managed_links", [])
    assert not [row for row in links if "digest" in row]


@pytest.mark.feature("profile-native-install")
def test_uninstall_keeps_what_someone_changed_in_a_managed_folder(
    machine: Any, doctrine_world: dict[str, Path]
) -> None:
    disclose(doctrine_world["profiles"])
    _install(machine, "claude")
    _write(_skills("claude") / "eng-skill" / "notes.md", "MY NOTES\n")

    _uninstall(machine)

    assert not (_skills("claude") / "eng-skill").exists()
    kept = list((Path.home() / ".agentihooks" / "set-aside").glob("*eng-skill/notes.md"))
    assert [path.read_text() for path in kept] == ["MY NOTES\n"]


@pytest.mark.feature("profile-native-install")
def test_codex_and_copilot_share_the_skill_folders_until_the_last_one_leaves(
    machine: Any, doctrine_world: dict[str, Path]
) -> None:
    from scripts.profiles import native

    disclose(doctrine_world["profiles"])
    _install(machine, "codex")
    _install(machine, "copilot")
    skills = _skills("codex")

    native.withdraw("codex")
    assert (skills / "eng-skill" / "SKILL.md").is_file()
    native.withdraw("copilot")
    assert not (skills / "eng-skill").exists()


@pytest.mark.feature("profile-native-install")
@pytest.mark.parametrize("order", [("codex", "copilot"), ("copilot", "codex")])
def test_a_disclosed_harness_leaves_an_inline_neighbour_its_skills(
    machine: Any, doctrine_world: dict[str, Path], order: tuple[str, str]
) -> None:
    profiles = doctrine_world["profiles"]
    _write(profiles / "plain" / "profile.yml", "name: plain\n")
    _commit(doctrine_world["bundle"], "an inline profile")
    disclose(profiles)
    chains = {"codex": "engineer", "copilot": "plain"}
    for target in (*order, *order):
        _install(machine, target, chains[target])

    listed = {path.parent.name for path in _skills("codex").glob("*/SKILL.md")}
    assert {"pkg-skill", "bundle-skill", *FRONT} <= listed


@pytest.mark.feature("profile-native-install")
def test_a_codex_install_keeps_the_rule_the_operator_placed_by_hand(
    machine: Any, doctrine_world: dict[str, Path]
) -> None:
    _write(Path.home() / ".claude" / "rules" / "mine.md", "MY OWN RULE\n")
    disclose(doctrine_world["profiles"])
    _install(machine, "codex")
    assert "MY OWN RULE" in _persona("codex").read_text()


@pytest.mark.feature("profile-native-install")
def test_the_doctrine_command_finds_an_installed_home(
    machine: Any, doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.doctrine import cli

    disclose(doctrine_world["profiles"])
    _install(machine, "copilot")
    capsys.readouterr()
    assert cli.main(["read", "ci#2.1"]) == 0
    assert capsys.readouterr().out.startswith("## 2.1 Fast Lane")


def _install_beside_the_first_save(machine: Any, monkeypatch: pytest.MonkeyPatch, project: Path) -> threading.Thread:
    """A project install that starts right before the first write of the record and still waits two seconds later."""
    project.mkdir()
    arguments = argparse.Namespace(path=str(project), profile="engineer")
    beside = threading.Thread(target=machine.install_project, args=(arguments,), daemon=True)
    save = machine._save_state

    def save_after_the_install_had_its_chance(state: dict[str, Any]) -> None:
        if beside.ident is None:
            beside.start()
            beside.join(2)
            assert beside.is_alive()
        save(state)

    monkeypatch.setattr(machine, "_save_state", save_after_the_install_had_its_chance)
    return beside


@pytest.mark.feature("install-record-lock")
def test_an_uninstall_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(machine, "codex")
    project = tmp_path / "project"
    beside = _install_beside_the_first_save(machine, monkeypatch, project)
    _uninstall(machine)
    beside.join(30)

    assert not beside.is_alive()
    targets = json.loads(machine.STATE_JSON.read_text())["targets"]
    assert list(targets.get("projects", {})) == [str(project.resolve())]
    assert targets["global"] == {}


@pytest.mark.feature("install-persona-same-bytes")
@pytest.mark.parametrize("mine", ["", "\n## My notes\n\nMINE\n", "MINE, no blank line above\n"])
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_a_repeated_install_leaves_the_same_bytes(machine: Any, target: str, mine: str) -> None:
    _install(machine, target)
    persona = _persona(target)
    persona.write_text(persona.read_text() + mine)
    before = persona.read_bytes()

    for _ in range(2):
        _install(machine, target)
        assert persona.read_bytes() == before


@pytest.mark.feature("install-persona-text-above")
@pytest.mark.parametrize("below", ["", "\n## My notes\n\nBELOW\n"])
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_a_repeated_install_replaces_only_its_own_part(machine: Any, target: str, below: str) -> None:
    _install(machine, target)
    persona = _persona(target)
    managed = persona.read_text()
    persona.write_text(f"# Mine\n\nABOVE\n\n{managed.replace('TWO MARKER', 'STALE')}{below}")

    for _ in range(2):
        _install(machine, target)
        assert persona.read_text() == f"# Mine\n\nABOVE\n\n{managed}{below}"


@pytest.mark.feature("install-persona-text-above")
@pytest.mark.parametrize("below", ["", "\n## My notes\n\nBELOW\n"])
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_an_uninstall_removes_only_its_own_part(machine: Any, target: str, below: str) -> None:
    _install(machine, target)
    persona = _persona(target)
    persona.write_text(f"# Mine\n\nABOVE\n{persona.read_text()}{below}")

    _uninstall(machine)

    assert persona.read_text() == f"# Mine\n\nABOVE\n{below}"


@pytest.mark.feature("update-record-lock")
def test_an_update_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(machine, "codex")
    project = tmp_path / "project"
    beside = _install_beside_the_first_save(machine, monkeypatch, project)
    monkeypatch.setattr("scripts.updater.run_update", lambda **_k: 0)
    monkeypatch.setattr("scripts.updater.version_after_upgrade", lambda: "9.9.9")
    monkeypatch.setattr(sys, "argv", ["agentihooks", "update"])
    with pytest.raises(SystemExit) as ended:
        machine.main()
    beside.join(30)

    assert ended.value.code == 0
    assert not beside.is_alive()
    state = json.loads(machine.STATE_JSON.read_text())
    assert list(state["targets"].get("projects", {})) == [str(project.resolve())]
    assert state["version"] == "9.9.9"


def _user_bundle(tmp_path: Path) -> Path:
    folder = tmp_path.resolve() / "mine"
    (folder / "profiles").mkdir(parents=True)
    return folder


def _state_after(
    command: Callable[[], object], machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, Any]:
    """The record once ``command`` and the project install that started beside it both ended."""
    project = tmp_path / "project"
    beside = _install_beside_the_first_save(machine, monkeypatch, project)
    command()
    beside.join(30)

    assert not beside.is_alive()
    state: dict[str, Any] = json.loads(machine.STATE_JSON.read_text())
    assert list(state["targets"].get("projects", {})) == [str(project.resolve())]
    return state


@pytest.mark.feature("herdr-bundle-record-lock")
def test_a_herdr_choice_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(machine, "codex")

    state = _state_after(lambda: herdr_setup.main(["disable"]), machine, monkeypatch, tmp_path)

    assert state["herdr"]["enabled"] is False


@pytest.mark.feature("herdr-bundle-record-lock")
def test_a_herdr_apply_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(tmp_path / "herdr.toml"))
    monkeypatch.setattr(herdr_setup, "resume_off", lambda: False)
    _install(machine, "codex")

    state = _state_after(lambda: herdr_setup.main(["apply"]), machine, monkeypatch, tmp_path)

    assert state["herdr"]["resume_released"]


@pytest.mark.feature("herdr-bundle-record-lock")
def test_a_bundle_link_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mine = _user_bundle(tmp_path)
    _install(machine, "codex")

    state = _state_after(lambda: bundles.cmd_bundle("link", str(mine), user=True), machine, monkeypatch, tmp_path)

    assert state["user_bundle"]["path"] == str(mine)


@pytest.mark.feature("herdr-bundle-record-lock")
def test_a_bundle_unlink_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bundles.cmd_bundle("link", str(_user_bundle(tmp_path)), user=True)
    _install(machine, "codex")

    state = _state_after(lambda: bundles.cmd_bundle("unlink", user=True), machine, monkeypatch, tmp_path)

    assert "user_bundle" not in state


def _ends(command: Callable[[], object]) -> bool:
    running = threading.Thread(target=command, daemon=True)
    running.start()
    running.join(30)
    return not running.is_alive()


@pytest.mark.feature("herdr-bundle-record-lock")
@pytest.mark.parametrize("action", ["list", "layer"])
def test_a_bundle_command_that_only_reads_waits_for_no_install(
    machine: Any, action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with machine._sync_lock():
        assert _ends(lambda: bundles.cmd_bundle(action))
    assert str(machine._get_bundle_path()) in capsys.readouterr().out


@pytest.mark.feature("herdr-bundle-record-lock")
def test_a_herdr_status_waits_for_no_install(
    machine: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(herdr_setup, "binary", lambda: None)
    with machine._sync_lock():
        assert _ends(lambda: herdr_setup.main(["status"]))
    assert "binary=missing" in capsys.readouterr().out


KILLED_INSTALL = """
import os, signal, sys
from pathlib import Path
from scripts.platform_compat import file_lock
with file_lock(Path(sys.argv[1])):
    os.kill(os.getpid(), signal.SIGKILL)
"""


@pytest.mark.feature("herdr-bundle-record-lock")
def test_the_lock_of_a_killed_install_holds_no_command(machine: Any, tmp_path: Path) -> None:
    killed = subprocess.run(
        [sys.executable, "-c", KILLED_INSTALL, str(machine._SYNC_LOCK_FILE)],
        cwd=Path(__file__).resolve().parents[2],
        check=False,
    )
    assert killed.returncode == -signal.SIGKILL
    assert machine._SYNC_LOCK_FILE.exists()

    assert _ends(lambda: bundles.cmd_bundle("link", str(_user_bundle(tmp_path)), user=True))
    assert _ends(lambda: herdr_setup.main(["disable"]))
    state = json.loads(machine.STATE_JSON.read_text())
    assert state["user_bundle"]["path"] == str(tmp_path.resolve() / "mine")
    assert state["herdr"]["enabled"] is False
