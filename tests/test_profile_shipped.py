import os
import subprocess
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.profiles import shipped
from tests.test_profile_render import _commit, world  # noqa: F401

pytestmark = pytest.mark.unit


def _git(root: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t"}
    env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", tmp_path / "builtins")
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", tmp_path / "roles")
    root = tmp_path / "bundle"
    _write(root / "profiles" / "anton" / "CLAUDE.md")
    _write(root / "profiles" / "smith" / "CLAUDE.md")
    _write(root / "profiles" / "README.md")
    _write(root / "docs" / "guide" / "notes.md")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "one")
    _git(root, "rm", "-rq", "profiles/smith")
    _git(root, "commit", "-qm", "two")
    (root / "profiles" / "smith" / ".claude" / "agents").mkdir(parents=True)
    _write(root / "profiles" / "draft" / "CLAUDE.md")
    return root


@pytest.mark.feature("profile-home-retire-unshipped")
def test_tracked_lists_only_the_profile_folders_git_tracks(bundle: Path) -> None:
    assert shipped.tracked(bundle) == {"anton"}


@pytest.mark.feature("profile-home-retire-unshipped")
def test_tracked_is_unknown_outside_a_git_checkout_or_below_its_top(bundle: Path, tmp_path: Path) -> None:
    _write(tmp_path / "plain" / "profiles" / "anton" / "CLAUDE.md")
    _write(bundle / "nested" / "profiles" / "anton" / "CLAUDE.md")
    assert shipped.tracked(tmp_path / "plain") is None
    assert shipped.tracked(bundle / "nested") is None


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_profile_the_bundle_history_held_and_no_source_ships_is_retired(bundle: Path) -> None:
    retired = shipped.retired([bundle, None], {})
    assert retired("smith")
    assert not retired("anton")
    assert not retired("draft")
    assert not retired("never")


@pytest.mark.feature("profile-home-retire-unshipped")
def test_built_in_package_and_linked_profiles_are_never_retired(bundle: Path, tmp_path: Path) -> None:
    for name in ("builtin", "role"):
        _write(tmp_path / "bundle" / "profiles" / name / "CLAUDE.md")
        _git(bundle, "add", "-A")
        _git(bundle, "commit", "-qm", name)
        _git(bundle, "rm", "-rq", f"profiles/{name}")
        _git(bundle, "commit", "-qm", f"drop {name}")
    (profile_chain.BUILT_IN_PROFILES / "builtin").mkdir(parents=True)
    (profile_chain.PACKAGE_ROLES / "role").mkdir(parents=True)
    retired = shipped.retired([bundle], {"smith": tmp_path / "linked"})
    assert not any(retired(name) for name in ("builtin", "role", "package:role", "smith"))


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_bundle_outside_git_never_retires_a_profile(tmp_path: Path) -> None:
    _write(tmp_path / "plain" / "profiles" / "anton" / "CLAUDE.md")
    retired = shipped.retired([tmp_path / "plain"], {})
    assert not retired("anton")
    assert not retired("smith")


@pytest.mark.feature("profile-home-retire-unshipped")
def test_init_retires_a_home_whose_profile_the_bundle_stopped_shipping(
    world: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.profiles import homes, render

    install = world["install"]
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(install, "install_global", lambda args: None)
    monkeypatch.setattr(install, "_update_bashrc_block", lambda: None)
    monkeypatch.setattr(homes, "GRACE_SECONDS", 0)
    monkeypatch.setattr(homes, "live_homes", lambda: [])
    render.render_claude("rb-role")
    render.render_claude("rb-other")
    _git(world["bundle"], "rm", "-rq", "profiles/rb-other")
    _commit(world["bundle"], "drop rb-other")
    (world["bundle"] / "profiles" / "rb-other" / ".claude" / "agents").mkdir(parents=True)

    install.cmd_init_unified(Namespace(profile="rb-role"))

    assert render.profile_dir("rb-other") is None
    assert not (render.rendered_root() / homes.HOMES / "rb-other").exists()
    assert render.profile_dir("rb-role") is not None
    lines = capsys.readouterr().out.splitlines()
    retired = "Retired the rb-other profile home: its profile is no longer shipped"
    assert f"{install._GREEN}[OK]{install._RESET} {retired}" in lines
    assert f"{install._GREEN}[OK]{install._RESET} Re-rendered the rb-role profile home" in lines


@pytest.mark.feature("profile-home-retire-unshipped")
def test_init_keeps_a_retired_home_in_use_without_rendering_it_again(
    world: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.profiles import homes, render

    install = world["install"]
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(install, "install_global", lambda args: None)
    monkeypatch.setattr(install, "_update_bashrc_block", lambda: None)
    monkeypatch.setattr(homes, "GRACE_SECONDS", 0)
    home = render.render_claude("rb-other")
    monkeypatch.setattr(homes, "live_homes", lambda: [home])
    _git(world["bundle"], "rm", "-rq", "profiles/rb-other")
    _commit(world["bundle"], "drop rb-other")
    (world["bundle"] / "profiles" / "rb-other" / ".claude" / "agents").mkdir(parents=True)
    rendered = render.profile_dir("rb-other")

    install.cmd_init_unified(Namespace(profile="rb-role"))

    assert render.profile_dir("rb-other") == rendered
    lines = capsys.readouterr().out.splitlines()
    kept = "[--] Profile home rb-other kept as it was: in use or not compiled"
    assert f"{install._DIM}{kept}{install._RESET}" in lines
    assert not any("Re-rendered the rb-other" in line for line in lines)


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_profile_the_bundle_no_longer_ships_is_not_rendered_from_its_leftover_folder(
    world: dict[str, Any],  # noqa: F811
) -> None:
    from scripts.profiles import render

    _git(world["bundle"], "rm", "-rq", "profiles/rb-other")
    _commit(world["bundle"], "drop rb-other")
    _write(world["bundle"] / "profiles" / "rb-other" / "CLAUDE.md", "leftover")

    with pytest.raises(ValueError, match="'rb-other' is no longer shipped by its bundle"):
        render.render_claude("rb-other")

    assert render.profile_dir("rb-other") is None


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_shipped_profile_does_not_render_a_retired_parent_from_its_leftover_folder(
    world: dict[str, Any],  # noqa: F811
) -> None:
    from scripts.profiles import render

    _git(world["bundle"], "rm", "-rq", "profiles/rb-kit")
    _commit(world["bundle"], "drop rb-kit")
    _write(world["bundle"] / "profiles" / "rb-kit" / "profile.yml", "name: rb-kit\n")

    with pytest.raises(ValueError, match="'rb-kit' is no longer shipped by its bundle"):
        render.render_claude("rb-role")

    assert render.profile_dir("rb-role") is None


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_linked_profile_keeps_a_name_the_bundle_stopped_shipping(
    world: dict[str, Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    from scripts.profiles import render

    install = world["install"]
    _git(world["bundle"], "rm", "-rq", "profiles/rb-other")
    _commit(world["bundle"], "drop rb-other")
    assert render._retired()("rb-other") is True
    state = install._load_state()
    state["linked_profiles"] = [{"name": "rb-other", "path": str(tmp_path / "linked")}]
    install._save_state(state)

    assert render._retired()("rb-other") is False


@pytest.mark.feature("profile-home-retire-unshipped")
def test_a_missing_linked_bundle_retires_nothing(world: dict[str, Any], tmp_path: Path) -> None:  # noqa: F811
    from scripts.profiles import render

    install = world["install"]
    _git(world["bundle"], "rm", "-rq", "profiles/rb-other")
    _commit(world["bundle"], "drop rb-other")
    install._save_state({"bundle": {"path": str(tmp_path / "missing")}})

    assert render._retired()("rb-other") is False
