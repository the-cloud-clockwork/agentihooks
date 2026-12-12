import os
import subprocess
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.profiles import shipped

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
