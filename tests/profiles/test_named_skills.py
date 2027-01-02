"""A compiled home without a package role lists its front door skills in full and every other skill by name only."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import _install, _uninstall
from tests.profiles.test_native_install import machine as machine
from tests.test_install_operator_home import plain as plain
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

KEY = "skillOverrides"
DOOR = "version: 1\nskills:\n  front_door: [pkg-skill]\n"


def _home() -> Path:
    return Path.home() / ".claude"


def _settings(home: Path) -> dict[str, Any]:
    return json.loads((home / "settings.json").read_text())


def _named(home: Path) -> set[str]:
    found = _settings(home).get(KEY, {})
    assert set(found.values()) <= {"name-only"}
    return set(found)


def _listed(home: Path) -> set[str]:
    return {path.parent.name for path in (home / "skills").glob("*/SKILL.md")}


def _switch(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    from hooks import config

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", on)


@pytest.mark.feature("operator-home-names-other-skills")
def test_the_own_home_names_every_skill_outside_its_front_door(machine: Any, plain: dict[str, Path]) -> None:
    _install(machine, "claude", "plain")
    home = _home()
    assert "bundle-skill" in _listed(home) - _named(home)
    assert "pkg-skill" in _named(home) <= _listed(home)
    assert (home / "skills" / "pkg-skill" / "scripts" / "run.sh").is_file()


@pytest.mark.feature("operator-home-names-other-skills")
def test_a_role_home_names_no_skill(machine: Any, plain: dict[str, Path]) -> None:
    _install(machine, "claude", "engineer")
    home = _home()
    assert KEY not in _settings(home)
    assert "pkg-skill" not in _listed(home)


@pytest.mark.feature("operator-home-names-other-skills")
@pytest.mark.parametrize("force", [False, True])
def test_the_way_back_and_an_uninstall_take_the_names_out(
    machine: Any, plain: dict[str, Path], monkeypatch: pytest.MonkeyPatch, force: bool
) -> None:
    _install(machine, "claude", "plain")
    assert _named(_home())
    _switch(monkeypatch, False)
    if force:
        from scripts.profiles import skills_cache

        state = machine._load_state()
        kept = (*machine._IDENTITY_STATE_KEYS, *skills_cache.RECORDS)
        machine._save_state({key: state[key] for key in kept if key in state})
    _install(machine, "claude", "plain")
    assert KEY not in _settings(_home())
    _switch(monkeypatch, True)
    _install(machine, "claude", "plain")
    assert _named(_home())
    _uninstall(machine)
    settings = _home() / "settings.json"
    assert not settings.exists() or KEY not in json.loads(settings.read_text())


@pytest.mark.feature("operator-home-names-other-skills")
def test_the_operators_own_skill_and_choice_stay(
    machine: Any, plain: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home()
    own = _write(home / "skills" / "pkg-skill" / "SKILL.md", "---\nname: pkg-skill\ndescription: HIS OWN\n---\n")
    _write(plain["package"] / "skills" / "late-skill" / "SKILL.md", "---\nname: late-skill\n---\n")
    _write(home / "settings.json", json.dumps({KEY: {"late-skill": "off", "his-skill": "user-invocable-only"}}))
    _install(machine, "claude", "plain")
    his = {"late-skill": "off", "his-skill": "user-invocable-only"}
    found = _settings(home)[KEY]
    assert {name: found.get(name) for name in his} == his
    assert "pkg-skill" not in found
    assert "HIS OWN" in own.read_text()
    _switch(monkeypatch, False)
    _install(machine, "claude", "plain")
    assert _settings(home)[KEY] == his


@pytest.mark.feature("operator-home-names-other-skills")
def test_a_refresh_names_a_skill_that_came_later(machine: Any, plain: dict[str, Path]) -> None:
    from scripts.profiles import native
    from scripts.targets.claude_target import ClaudeAdapter

    _install(machine, "claude", "plain")
    _write(plain["package"] / "skills" / "late-skill" / "SKILL.md", "---\nname: late-skill\n---\n")
    assert native.refresh(ClaudeAdapter())
    assert "late-skill" in _named(_home())


@pytest.mark.feature("operator-home-names-other-skills")
def test_the_front_door_of_the_profile_file_stands_with_the_switch_on_only(
    machine: Any, plain: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(plain["profiles"] / "plain" / "doctrine.yaml", DOOR)
    _commit(plain["bundle"], "a front door of its own")
    _install(machine, "claude", "plain")
    home = _home()
    assert "pkg-skill" in _listed(home) - _named(home)
    assert "bundle-skill" in _named(home)
    _switch(monkeypatch, False)
    _install(machine, "claude", "plain")
    assert "bundle-skill" in _listed(home) and "pkg-skill" not in _listed(home)


@pytest.mark.feature("operator-home-names-other-skills")
def test_a_role_keeps_its_list_beside_a_front_door_of_its_own(machine: Any, plain: dict[str, Path]) -> None:
    role = plain["profiles"] / "engineer"
    (role / "profile.yml").write_text((role / "profile.yml").read_text() + "disclosure:\n  skills: [eng-skill]\n")
    _write(role / "doctrine.yaml", DOOR)
    _commit(plain["bundle"], "a role with both")
    _install(machine, "claude", "engineer")
    assert {"eng-skill", "pkg-skill"} <= _listed(_home())


@pytest.mark.feature("operator-home-names-other-skills")
def test_a_rendered_home_names_them_and_its_codex_and_copilot_homes_do_not_list_them(
    world: dict[str, Any], plain: dict[str, Path]
) -> None:
    from scripts.profiles import doctrine, render

    homes = {
        "claude": render.render_claude("plain"),
        "codex": render.render_codex("plain"),
        "copilot": render.render_copilot("plain"),
    }
    claude = homes["claude"]
    assert claude is not None
    assert "pkg-skill" in _named(claude) <= _listed(claude)
    assert "bundle-skill" in _listed(claude) - _named(claude)
    assert doctrine.read(claude, "skill/pkg-skill").startswith("---\nname: pkg-skill")
    assert (claude / "doctrine" / "skills" / "pkg-skill" / "SKILL.md").is_file()
    for target in ("codex", "copilot"):
        home = homes[target]
        assert home is not None
        assert "bundle-skill" in _listed(home) and "pkg-skill" not in _listed(home)
        assert (home / "skills" / "pkg-skill" / "scripts" / "run.sh").is_file()
    assert render.render_claude("plain") is None


@pytest.mark.feature("operator-home-names-other-skills")
def test_the_size_table_counts_a_named_skill_by_its_name(world: dict[str, Any], plain: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, measure, render

    home = render.render_claude("plain")
    assert home is not None
    named = _named(home)
    texts = {path.parent.name: path.read_text() for path in (home / "skills").glob("*/SKILL.md")}
    told = "".join(name if name in named else doctrine.describe(text) for name, text in texts.items())
    row = next(line for line in measure.static(home) if "skills listed" in line)
    assert row.endswith(f"{len(texts)} skills")
    assert f"{len(told):>8} characters" in row
