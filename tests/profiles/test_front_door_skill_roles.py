"""A front door skill that names roles is listed only in the compiled homes of those roles."""

from pathlib import Path
from typing import Any

import pytest

from hooks.doctrine.layers import Layer
from tests.profiles.test_rendered_homes import FLEET_DOCTRINE, _rendered, _switch
from tests.profiles.test_rendered_homes import fleet_world as fleet_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

ROLES = ("master", "cicd", "engineer")
SCOPED, COMMON = "audit-probe", "common-probe"
BY_ROLE = f"front_door: [{COMMON}, {{name: {SCOPED}, roles: [cicd, master]}}]\n"


@pytest.fixture
def role_world(fleet_world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fixture bundle with a master, a cicd and an engineer profile, two skills and the switch on."""
    bundle: Path = fleet_world["bundle"]
    for role in ROLES:
        _write(bundle / "profiles" / role / "profile.yml", f"name: {role}\n")
        _write(bundle / "profiles" / role / "CLAUDE.md", f"{role} persona\n")
    for skill in (SCOPED, COMMON):
        text = f"---\nname: {skill}\ndescription: A probe\n---\n\n{skill} BODY MARKER\n"
        _write(bundle / ".claude" / "skills" / skill / "SKILL.md", text)
    _named(bundle, BY_ROLE)
    _switch(monkeypatch, True)
    return bundle


def _named(bundle: Path, door: str) -> None:
    _write(bundle / "doctrine.yaml", FLEET_DOCTRINE + door)
    _commit(bundle, "front door")


def _lists(home: Path, skill: str) -> bool:
    return (home / "skills" / skill / "SKILL.md").is_file()


@pytest.mark.feature("front-door-skills-by-role")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize(("role", "has"), [("master", True), ("cicd", True), ("engineer", False)])
def test_a_skill_with_roles_is_listed_only_in_the_homes_of_those_roles(
    role_world: Path, target: str, role: str, has: bool
) -> None:
    from scripts.profiles import doctrine, render

    home = _rendered(target, role)

    assert _lists(home, SCOPED) is has
    assert _lists(home, COMMON)
    assert (SCOPED in render.binding.inspect(home, role, target)["skills"]) is has
    assert f"{SCOPED} BODY MARKER" in doctrine.read(home, f"skill/{SCOPED}")


@pytest.mark.feature("front-door-skills-by-role")
@pytest.mark.parametrize(
    ("package", "bundle", "listing"),
    [
        ("roles: [master]", "roles: [cicd]", ["master", "cicd"]),
        ("roles: [master]", "roles: []", [*ROLES]),
        ("roles: []", "roles: [master]", [*ROLES]),
    ],
)
def test_the_roles_of_a_skill_join_across_layers_and_a_layer_without_roles_opens_it(
    role_world: Path, tmp_path: Path, package: str, bundle: str, listing: list[str]
) -> None:
    door = f"front_door: [{{name: {SCOPED}, "
    _write(tmp_path / "package-features" / "doctrine.yaml", f"version: 1\n{door}{package}}}]\n")
    _named(role_world, f"{door}{bundle}}}]\n")

    assert [role for role in ROLES if _lists(_rendered(name=role), SCOPED)] == listing


@pytest.mark.feature("front-door-skills-by-role")
def test_a_skill_the_profile_names_itself_stays_whatever_roles_the_sidecar_gives(role_world: Path) -> None:
    manifest = role_world / "profiles" / "engineer" / "profile.yml"
    manifest.write_text(f"{manifest.read_text()}disclosure:\n  skills: [{SCOPED}]\n")
    _commit(role_world, "engineer names it")

    assert _lists(_rendered(name="engineer"), SCOPED)


@pytest.mark.feature("front-door-skills-by-role")
def test_an_inline_home_lists_the_skill_for_every_role(role_world: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _switch(monkeypatch, False)

    assert all(_lists(_rendered(name=role), SCOPED) for role in ROLES)


@pytest.mark.feature("front-door-skills-by-role")
@pytest.mark.parametrize("whole", [False, True])
def test_skills_and_sections_take_the_same_roles_of_a_chain(tmp_path: Path, whole: bool) -> None:
    from scripts.profiles import compiled

    dirs = [(name, tmp_path / name) for name in ("engineer", "tuner")]
    for name, path in dirs:
        _write(path / "CLAUDE.md", f"{name} persona\n")
    kernel = "kernel:\n  tuner: {path: tuner/CLAUDE.md}\n" if whole else ""
    section = "sections:\n  probe: {level: role, roles: [tuner], digest: SECTION MARKER}\n"
    door = f"front_door: [{{name: {SCOPED}, roles: [tuner]}}]\n"
    _write(tmp_path / "doctrine.yaml", f"version: 1\n{kernel}{section}{door}")
    found = compiled.origins([Layer("bundle", tmp_path)], {})

    assert ("SECTION MARKER" in compiled.build(found, dirs).role) is not whole
    assert compiled.front_skills(found, dirs) == ([] if whole else [SCOPED])
