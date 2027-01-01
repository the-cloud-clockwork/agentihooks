"""The skill sync cache: real folders, refreshed on a hash mismatch, recorded, and taken back by their record alone."""

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import deps_preflight, install
from tests import test_install as install_tests


def _skill(root: Path, name: str, text: str = "BODY\n") -> Path:
    folder = root / name
    (folder / "scripts").mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\n---\n{text}")
    script = folder / "scripts" / "run.sh"
    script.write_text("#!/usr/bin/env bash\necho RUN\n")
    script.chmod(0o755)
    return folder


def _text(folder: Path) -> str:
    assert folder.is_dir() and not folder.is_symlink()
    return (folder / "SKILL.md").read_text()


@pytest.fixture
def layer(tmp_path: Path) -> Path:
    return tmp_path / "layer" / "skills"


@pytest.fixture
def skills() -> Path:
    return install.CLAUDE_HOME / "skills"


@pytest.mark.feature("skill-sync-cache")
def test_the_manifest_has_the_shape_and_the_hashes_of_the_library(layer: Path) -> None:
    from scripts.profiles import skills_cache

    folder = _skill(layer, "deploy")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "run.pyc").write_text("cache")
    (folder / "run").symlink_to("scripts/run.sh")

    found = skills_cache.manifest(folder)

    assert found["skill"] == "deploy"
    assert found["files"] == [
        {"path": name, "size": len(data), "hash": f"sha256:{hashlib.sha256(data).hexdigest()}"}
        for name in ("SKILL.md", "scripts/run.sh")
        for data in [(folder / name).read_bytes()]
    ]
    assert (found["modes"], found["links"]) == ({"scripts/run.sh": 0o111}, {"run": "scripts/run.sh"})


@pytest.mark.feature("skill-sync-cache")
def test_the_digest_of_a_folder_is_the_one_earlier_installs_recorded(layer: Path) -> None:
    from scripts.profiles import skills_cache

    folder = _skill(layer, "deploy")
    (folder / "scripts-extra.md").write_text("EXTRA\n")
    (folder / "run").symlink_to("scripts/run.sh")
    expected = hashlib.sha256()
    for name in ("SKILL.md", "run", "scripts/run.sh", "scripts-extra.md"):
        path = folder / name
        bits = 0o111 if name == "scripts/run.sh" else 0
        entry = "link:scripts/run.sh" if name == "run" else f"{bits}:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        expected.update(f"{name}\0{entry}\0".encode())

    assert skills_cache.digest(folder) == expected.hexdigest()
    assert skills_cache.digest(folder / "run") == skills_cache.digest(folder / "gone") == ""


@pytest.mark.feature("skill-sync-cache")
def test_a_sync_copies_real_folders_and_records_each(layer: Path, skills: Path) -> None:
    from scripts.profiles import skills_cache

    source = _skill(layer, "deploy")
    report = skills_cache.sync(["deploy"], [layer], skills, "claude")

    assert _text(skills / "deploy") == _text(source)
    assert os.access(skills / "deploy" / "scripts" / "run.sh", os.X_OK)
    assert (report.written, report.kept, report.skipped, report.removed) == (("deploy",), (), (), ())
    row = install._load_state()["managed_skills"][str(skills / "deploy")]
    assert row["target"] == str(source) and row["owners"] == ["claude"]
    assert row["digest"] == skills_cache.digest(source)
    assert skills_cache.sync(["deploy"], [layer], skills, "claude").kept == ("deploy",)


@pytest.mark.feature("skill-sync-cache")
def test_a_stale_copy_is_refreshed_and_a_hand_edited_one_set_aside(layer: Path, skills: Path) -> None:
    from scripts.profiles import skills_cache

    _skill(layer, "deploy")
    skills_cache.sync(["deploy"], [layer], skills, "claude")
    _skill(layer, "deploy", "NEW\n")
    assert skills_cache.sync(["deploy"], [layer], skills, "claude").written == ("deploy",)
    assert _text(skills / "deploy").endswith("NEW\n")
    aside = install.AGENTIHOOKS_STATE_DIR / "set-aside"
    assert not aside.exists()

    (skills / "deploy" / "SKILL.md").write_text("EDITED\n")
    skills_cache.sync(["deploy"], [layer], skills, "claude")
    assert _text(skills / "deploy").endswith("NEW\n")
    assert [(path / "SKILL.md").read_text() for path in aside.iterdir()] == ["EDITED\n"]


@pytest.mark.feature("skill-sync-cache")
def test_an_operator_folder_and_an_operator_link_stay(layer: Path, skills: Path, tmp_path: Path) -> None:
    from scripts.profiles import skills_cache

    _skill(layer, "deploy")
    _skill(layer, "linked")
    mine = _skill(tmp_path / "mine", "linked", "MINE\n")
    (skills / "deploy").mkdir(parents=True)
    (skills / "deploy" / "SKILL.md").write_text("MINE\n")
    (skills / "linked").symlink_to(mine)
    (skills / "gone").symlink_to(tmp_path / "unmounted")

    report = skills_cache.sync(["deploy", "linked"], [layer], skills, "claude")

    assert report.skipped == ("deploy", "linked") and report.written == ()
    assert _text(skills / "deploy") == "MINE\n"
    assert (skills / "linked").readlink() == mine and (skills / "gone").is_symlink()
    assert "managed_skills" not in install._load_state()


@pytest.mark.feature("skill-sync-cache")
def test_the_highest_layer_that_ships_a_skill_wins_and_a_dropped_skill_leaves(tmp_path: Path, skills: Path) -> None:
    from scripts.profiles import skills_cache

    low, high = tmp_path / "low", tmp_path / "high"
    _skill(low, "deploy", "LOW\n")
    _skill(low, "other")
    _skill(high, "deploy", "HIGH\n")
    skills_cache.sync(["deploy", "other"], [low, high], skills, "claude")
    assert _text(skills / "deploy").endswith("HIGH\n")

    shutil.rmtree(high)
    assert skills_cache.sync(["deploy"], [low, high], skills, "claude").removed == ("other",)
    assert _text(skills / "deploy").endswith("LOW\n")
    assert not (skills / "other").exists()


@pytest.mark.feature("skill-sync-cache")
def test_a_skill_of_a_read_only_bundle_is_copied_replaced_and_taken_back(layer: Path, skills: Path) -> None:
    from scripts.profiles import skills_cache

    source = _skill(layer, "deploy")
    folders = (source / "scripts", source)
    for text in ("FIRST\n", "SECOND\n"):
        for folder in folders:
            folder.chmod(0o755)
        _skill(layer, "deploy", text)
        for folder in folders:
            folder.chmod(0o555)
        assert skills_cache.sync(["deploy"], [layer], skills, "claude").written == ("deploy",)
        assert _text(skills / "deploy").endswith(text)
    for folder in folders:
        folder.chmod(0o755)
    assert skills_cache.sync([], [layer], skills, "claude").removed == ("deploy",)
    assert not (skills / "deploy").exists()


@pytest.mark.feature("skill-sync-cache")
def test_a_shared_folder_stays_until_its_last_owner_leaves(layer: Path, tmp_path: Path) -> None:
    from scripts.profiles import skills_cache

    shared = tmp_path / "shared"
    _skill(layer, "deploy")
    for owner in ("codex", "copilot"):
        skills_cache.sync(["deploy"], [layer], shared, owner)
    skills_cache.sync([], [layer], shared, "codex")
    assert _text(shared / "deploy")
    skills_cache.sync([], [layer], shared, "copilot")
    assert not (shared / "deploy").exists()
    assert install._load_state()["managed_skills"] == {}


@pytest.mark.feature("skill-sync-cache")
def test_a_recorded_link_becomes_a_copy_and_a_broken_one_leaves(layer: Path, skills: Path, tmp_path: Path) -> None:
    from scripts.profiles import skills_cache

    source = _skill(layer, "deploy")
    skills.mkdir(parents=True)
    (skills / "deploy").symlink_to(source)
    (skills / "gone").symlink_to(tmp_path / "gone")
    dropped = _skill(layer, "dropped")
    (skills / "dropped").symlink_to(dropped)
    install._state_record_link(skills / "dropped", dropped, "skills")
    install._state_record_link(skills / "deploy", source, "skills")
    install._state_record_link(skills / "gone", tmp_path / "gone", "skills")

    assert skills_cache.verify(skills) == [skills / "gone"]
    skills_cache.sync(["deploy"], [layer], skills, "claude")

    assert _text(skills / "deploy") and [path.name for path in skills.iterdir()] == ["deploy"]
    assert install._state_links() == {} and skills_cache.verify(skills) == []


@pytest.mark.feature("skill-sync-cache")
def test_a_sync_leaves_no_older_link_in_the_shared_folder_and_no_record_of_a_link_that_is_gone(
    layer: Path, tmp_path: Path
) -> None:
    from scripts.profiles import skills_cache
    from scripts.targets._common import agents_skills_home

    shared, elsewhere = agents_skills_home(), tmp_path / "elsewhere"
    shared.mkdir(parents=True, exist_ok=True)
    elsewhere.mkdir()
    _skill(layer, "deploy")
    dropped = _skill(layer, "dropped")
    for folder in (shared, elsewhere):
        (folder / "dropped").symlink_to(dropped)
        install._state_record_link(folder / "dropped", dropped, "skills")
    install._state_record_link(tmp_path / "ended" / "deploy", layer / "deploy", "skills")
    install._state_record_link(tmp_path / "ended" / "rule.md", layer / "rule.md", "rules")
    (shared / "mine").symlink_to(dropped)
    (elsewhere / "theirs").symlink_to(dropped)
    install._state_record_link(elsewhere / "theirs", layer / "deploy", "skills")

    report = skills_cache.sync(["deploy"], [layer], shared, "codex")

    assert report.removed == ("dropped",)
    assert not (shared / "dropped").exists() and (shared / "mine").is_symlink()
    assert (elsewhere / "dropped").is_symlink() and (elsewhere / "theirs").is_symlink()
    assert set(install._state_links()) == {str(elsewhere / "dropped"), str(tmp_path / "ended" / "rule.md")}


@pytest.mark.feature("skill-sync-cache")
def test_a_folder_an_earlier_install_recorded_among_the_links_is_still_ours(layer: Path, skills: Path) -> None:
    from scripts.profiles import skills_cache

    source = _skill(layer, "deploy")
    shutil.copytree(source, skills / "deploy")
    row = {"link": str(skills / "deploy"), "target": str(source), "kind": "skills", "owners": ["claude"]}
    state = install._load_state()
    state["managed_links"] = [{**row, "digest": skills_cache.digest(source), "listed": True}]
    install._save_state(state)
    _skill(layer, "deploy", "NEW\n")

    assert skills_cache.sync(["deploy"], [layer], skills, "claude").written == ("deploy",)
    assert install._load_state()["managed_links"] == []
    assert not (install.AGENTIHOOKS_STATE_DIR / "set-aside").exists()


@pytest.mark.parametrize("damage", ["changed", "gone"])
@pytest.mark.feature("skill-sync-cache")
def test_verify_names_a_damaged_copy_and_the_dependency_check_reports_it(
    layer: Path, skills: Path, capsys: pytest.CaptureFixture[str], damage: str
) -> None:
    from scripts.profiles import skills_cache

    _skill(layer, "deploy")
    skills_cache.sync(["deploy"], [layer], skills, "claude")
    assert skills_cache.verify(skills) == []
    assert deps_preflight.main(["check"]) == 0
    capsys.readouterr()
    if damage == "gone":
        shutil.rmtree(skills / "deploy")
    else:
        (skills / "deploy" / "scripts" / "run.sh").unlink()

    assert skills_cache.verify(skills) == [skills / "deploy"]
    assert deps_preflight.main(["check"]) == 1
    assert capsys.readouterr().out == (
        f"missing: skill:deploy (skill) — damaged copy: {skills / 'deploy'}; run agentihooks init\n"
        "deps: 1 unsatisfied\n"
    )


@pytest.mark.feature("skill-sync-cache")
def test_an_operator_link_that_points_nowhere_is_no_finding(
    skills: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    skills.mkdir(parents=True)
    (skills / "personal").symlink_to(tmp_path / "unmounted")
    assert deps_preflight.main(["check"]) == 0
    assert capsys.readouterr().out == "deps: all satisfied\n"


@pytest.fixture
def tiny(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """An inline install of one small profile."""
    profiles = install_tests.TestInstallGlobalHonoursTarget()._tiny_profile(tmp_path)
    monkeypatch.setattr(install, "PROFILES_DIR", profiles)
    monkeypatch.setattr(install, "PACKAGE_FEATURES_DIR", tmp_path / "package")
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "_install_cli_tool", lambda: None)
    monkeypatch.setattr(install, "_resolve_hooks_python", lambda: Path(sys.executable))
    _skill(profiles / "tiny" / ".claude" / "skills", "deploy")

    def run() -> None:
        install.install_global(argparse.Namespace(profile="tiny", settings_profile="", install_target="claude"))

    return run


@pytest.mark.feature("skill-sync-cache")
def test_an_inline_install_copies_a_moved_skill_and_keeps_personal_files(
    tiny: Callable[[], None], skills: Path, tmp_path: Path
) -> None:
    tiny()
    assert _text(skills / "deploy").endswith("BODY\n")
    shutil.rmtree(install.PROFILES_DIR / "tiny" / ".claude" / "skills" / "deploy")
    _skill(tmp_path / "package" / "skills", "deploy", "MOVED\n")
    (skills / "personal").symlink_to(tmp_path / "unmounted")
    (skills / "notes.txt").write_text("personal")
    tiny()
    assert _text(skills / "deploy").endswith("MOVED\n")
    assert (skills / "personal").is_symlink() and (skills / "notes.txt").read_text() == "personal"

    shutil.rmtree(tmp_path / "package" / "skills")
    tiny()
    assert not (skills / "deploy").exists()


@pytest.mark.feature("skill-sync-cache")
def test_a_forced_reinstall_takes_the_claude_copies_and_keeps_the_record_of_the_rest(
    tiny: Callable[[], None], skills: Path, layer: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import reinstall_snapshot
    from scripts.profiles import skills_cache

    tiny()
    _skill(layer, "deploy")
    shared = tmp_path / "shared"
    skills_cache.sync(["deploy"], [layer], shared, "codex")
    (shared / "older").symlink_to(layer / "deploy")
    install._state_record_link(shared / "older", layer / "deploy", "skills")
    (skills / "mine").mkdir()
    listed = reinstall_snapshot.targets(install.CLAUDE_HOME, install.AGENTIHOOKS_STATE_DIR)
    assert skills / "deploy" in listed and skills / "mine" not in listed

    held: list[tuple[bool, bool, list[str]]] = []

    def installed(_args: argparse.Namespace) -> None:
        record = json.loads(install.STATE_JSON.read_text())["managed_skills"]
        held.append(((skills / "deploy").exists(), (skills / "mine").is_dir(), list(record)))

    with monkeypatch.context() as patched:
        patched.setattr(install, "install_global", installed)
        patched.setattr(install, "_update_bashrc_block", lambda: None)
        install.cmd_init_unified(argparse.Namespace(profile="tiny", force=True))
    assert held == [(False, True, [str(shared / "deploy")])]
    assert list(install._state_links()) == [str(shared / "older")]
    tiny()
    assert _text(skills / "deploy") and _text(shared / "deploy")


@pytest.mark.feature("skill-sync-cache")
def test_the_copies_of_one_source_leave_when_it_is_unlinked(layer: Path, skills: Path, tmp_path: Path) -> None:
    from scripts.profiles import skills_cache

    other = tmp_path / "other"
    _skill(layer, "deploy")
    _skill(other, "stays")
    skills_cache.sync(["deploy", "stays"], [layer, other], skills, "claude")
    install._sweep_symlinks_into(layer.parent)
    assert not (skills / "deploy").exists() and _text(skills / "stays")


@pytest.mark.feature("skill-sync-cache")
def test_nothing_links_a_skill_any_more() -> None:
    root = Path(install.__file__).parent
    assert not (root / "skill_links.py").exists()
    sources: dict[str, Any] = {
        name: (root / "targets" / f"{name}_target.py").read_text() for name in ("codex", "copilot")
    }
    assert [name for name, text in sources.items() if "_symlink_dir_contents" in text] == []
