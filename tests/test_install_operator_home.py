"""The operator's own home, compiled: a chain with no package role keeps every manifesto and stays inside 16,000."""

from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import _install, _persona
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

SIDECAR = (
    "version: 1\n"
    "documents:\n"
    "  core: {path: manifestos/ANTON-CORE-CI-MANIFESTO.md, title: Core CI}\n"
    "sections:\n"
    "  core.5:\n"
    "    document: core\n"
    "    title: Non-Negotiables\n"
    "    level: role\n"
    "    digest: FIVE DIGEST MARKER\n"
    "  core.2:\n"
    "    document: core\n"
    "    title: Code Only\n"
    "    level: request\n"
    "    digest: TWO DIGEST MARKER\n"
)


@pytest.fixture
def plain(doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from hooks import config

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    bundle = doctrine_world["bundle"]
    (bundle / "doctrine.yaml").write_text(SIDECAR)
    manifest = "name: plain\nextends: [dc-base]\ndisclosure:\n  skills: [bundle-skill]\n"
    _write(doctrine_world["profiles"] / "plain" / "profile.yml", manifest)
    _write(doctrine_world["profiles"] / "plain" / "CLAUDE.md", "PLAIN PROFILE MARKER\n")
    _commit(bundle, "plain profile")
    return doctrine_world


def _start(machine: Any, target: str = "claude", profile: str = "plain") -> str:
    _install(machine, target, profile)
    return _persona(target).read_text()


@pytest.mark.feature("operator-home-compiled")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_chain_without_a_package_role_keeps_every_manifesto(
    machine: Any, plain: dict[str, Path], target: str
) -> None:
    text = _start(machine, target)
    assert "PLAIN PROFILE MARKER" in text
    assert "FIVE DIGEST MARKER" in text
    row = next(line for line in text.splitlines() if line.startswith("core — "))
    assert {"2", "5"} <= set(row.partition(" → ")[0].replace(";", " ").split())


@pytest.mark.feature("operator-home-compiled")
def test_a_role_chain_still_gets_only_the_manifestos_of_its_role(machine: Any, plain: dict[str, Path]) -> None:
    manifesto = plain["bundle"] / "manifestos" / "ANTON-CORE-CI-MANIFESTO.md"
    manifesto.write_text(manifesto.read_text().replace("roles: [engineer]", "roles: [planner]"))
    _commit(plain["bundle"], "another role")
    text = _start(machine, profile="engineer")
    assert "PACKAGE ROLE MARKER" in text
    assert "FIVE DIGEST MARKER" not in text


@pytest.mark.feature("operator-home-compiled")
def test_a_start_text_over_the_limit_is_refused_and_the_last_home_stays(
    machine: Any, plain: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    def files() -> dict[str, str]:
        home = Path.home() / ".claude"
        return {str(path.relative_to(home)): path.read_text() for path in home.rglob("*") if path.is_file()}

    start = _start(machine)
    before = files()
    monkeypatch.setattr(render, "START_CEILING", len(start) - 1)
    (plain["profiles"] / "plain" / "CLAUDE.md").write_text("PLAIN PROFILE MARKER, LONGER\n")
    _write(plain["profiles"] / "plain" / ".claude" / "commands" / "late-command.md", "LATE COMMAND\n")
    with pytest.raises((ValueError, SystemExit)):
        _install(machine, "claude", "plain")
    assert files() == before


@pytest.mark.feature("operator-home-compiled")
def test_the_compiled_home_lists_only_its_front_door(machine: Any, plain: dict[str, Path]) -> None:
    import json

    from scripts.profiles import doctrine

    _start(machine)
    home = Path.home() / ".claude"
    named = json.loads((home / "settings.json").read_text())["skillOverrides"]
    assert {path.parent.name for path in (home / "skills").glob("*/SKILL.md")} - set(named) == {"bundle-skill"}
    assert "name: pkg-skill" in doctrine.read(home, "skill/pkg-skill")
    assert all("paths:" in path.read_text() for path in (home / "rules").glob("*.md"))


@pytest.mark.feature("operator-home-compiled")
def test_the_way_back_restores_the_listed_home(
    machine: Any, plain: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config

    def files() -> dict[str, str]:
        home = Path.home() / ".claude"
        found = [home / "CLAUDE.md", *(home / "rules").glob("*.md"), *(home / "skills").glob("*/SKILL.md")]
        return {str(path.relative_to(home)): path.read_text() for path in found}

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", False)
    _start(machine)
    before = files()
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    _start(machine)
    assert files() != before
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", False)
    _start(machine)
    assert files() == before


@pytest.mark.feature("profile-list-says-off")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_profile_with_a_list_can_say_off(machine: Any, plain: dict[str, Path], target: str) -> None:
    assert "FIVE DIGEST MARKER" in _start(machine, target)
    manifest = plain["profiles"] / "plain" / "profile.yml"
    manifest.write_text(manifest.read_text() + "  switch: off\n")
    _commit(plain["bundle"], "off beside the list")
    text = _start(machine, target)
    assert "FIVE DIGEST MARKER" not in text
    assert "# Doctrine on demand" in text
    assert "/bundle-skill" in text and "- skill/pkg-skill — " in text


@pytest.mark.feature("profile-list-says-off")
def test_a_switch_beside_a_list_holds_on_or_off_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.doctrine.schema import DoctrineError
    from scripts.profiles import doctrine, native

    dirs = [("seat", tmp_path)]
    manifest = tmp_path / "profile.yml"
    for environment in (True, False):
        monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", environment)
        for value, expected in (("  switch: off\n", False), ("  switch: on\n", True), ("", environment)):
            manifest.write_text(f"disclosure:\n  skills: [handoff]\n{value}")
            assert native.switched(dirs) is expected
            found = doctrine.declared(dirs, strict=True)
            assert found is not None and found.skills == ("handoff",)
    manifest.write_text("disclosure:\n  skills: [handoff]\n  switch: sometimes\n")
    with pytest.raises(DoctrineError, match="switch"):
        native.switched(dirs)
