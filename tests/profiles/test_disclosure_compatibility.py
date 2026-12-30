from importlib.metadata import version
from pathlib import Path

import pytest

from scripts.profiles import doctrine, render
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world


@pytest.mark.feature("profile-disclosure-validation")
def test_unknown_key_is_ignored_once_per_profile_key_and_build(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "profile.yml").write_text("disclosure:\n  future_capability: false\n  start: [shared/security]\n")
    for _ in range(3):
        found = doctrine.declared([("future-reader", tmp_path)])
        assert found is not None
        assert found.start == ("shared/security",)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "WARNING" in lines[0]
    assert "future-reader" in lines[0]
    assert "disclosure key future_capability" in lines[0]
    assert version("agentihooks") in lines[0]
    assert "ignored" in lines[0]


@pytest.mark.feature("profile-disclosure-validation")
def test_strict_reader_keeps_a_typo_red(tmp_path: Path) -> None:
    (tmp_path / "profile.yml").write_text("disclosure:\n  strat: [shared/security]\n")
    with pytest.raises(ValueError, match="profile strict-reader: disclosure key strat is unknown"):
        doctrine.declared([("strict-reader", tmp_path)], strict=True)


@pytest.mark.feature("profile-disclosure-validation")
def test_known_bad_value_still_refuses_alongside_unknown_key(tmp_path: Path) -> None:
    (tmp_path / "profile.yml").write_text("disclosure:\n  future_capability: true\n  skills: false\n")
    with pytest.raises(ValueError, match="profile bad-value: disclosure.skills must be a list of names"):
        doctrine.declared([("bad-value", tmp_path)])


@pytest.mark.feature("profile-disclosure-validation")
def test_render_keeps_starting_with_a_new_bundle_key(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = doctrine_world["profiles"] / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "disclosure:\n  made_up_launch_key: true\n")
    _commit(doctrine_world["bundle"], "newer disclosure key")
    home = render.render_claude("engineer")
    assert home is not None
    assert (home / "CLAUDE.md").is_file()
    lines = [line for line in capsys.readouterr().err.splitlines() if "made_up_launch_key" in line]
    assert len(lines) == 1
    assert "dc-base" in lines[0]
    assert version("agentihooks") in lines[0]


@pytest.mark.parametrize("location", ["profile.yml", "profiles/checked-profile/profile.yml"])
@pytest.mark.feature("profile-disclosure-validation")
def test_doctrine_check_reports_unknown_profile_keys_as_faults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], location: str
) -> None:
    from hooks.doctrine.layers import Layer
    from scripts.profiles import doctrine_check

    manifest = tmp_path / location
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("disclosure:\n  strat: []\n")
    assert doctrine_check.check(None, [Layer("checked-profile", tmp_path)]) == 1
    assert "profile checked-profile: disclosure key strat is unknown" in capsys.readouterr().out


@pytest.mark.feature("profile-disclosure-validation")
def test_init_agent_prepares_an_isolated_home_with_an_unknown_key(doctrine_world: dict[str, Path]) -> None:
    import argparse

    from scripts import init_agent

    manifest = doctrine_world["profiles"] / "dc-base" / "profile.yml"
    manifest.write_text(manifest.read_text() + "disclosure:\n  future_launch_option: true\n")
    _commit(doctrine_world["bundle"], "future launch option")
    args = argparse.Namespace(profile="engineer", handoff=False, resume=None, overlay=[], bundle_revision="")
    environment: dict[str, str] = {}
    init_agent._prepare_profile(args, "claude", [], environment)
    assert environment["AGENTIHOOKS_PROFILE"] == "engineer"
    assert (Path(environment["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md").is_file()
