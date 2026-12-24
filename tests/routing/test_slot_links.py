"""The folder of a claude ai slot, built directly: what it links, what it keeps and what it sets aside."""

import json
import os
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.profiles import binding
from scripts.routing import slot_links


@pytest.fixture
def source(tmp_path: Path) -> Path:
    main = tmp_path / "main" / ".claude"
    (main / slot_links.PLANS).mkdir(parents=True)
    (main / slot_links.PLANS / "shared.md").write_text("shared")
    (main / "settings.json").write_text("{}")
    for name in slot_links.FETCHED:
        (main / name).write_text("{}")
    return main


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    slot = tmp_path / "slot"
    slot.mkdir()
    return slot


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_new_slot_links_the_main_folder_and_holds_only_its_own_files(source: Path, folder: Path) -> None:
    target = slot_links.build(folder, source, {"account": "one"})
    assert target == folder / "claude"
    assert [entry.name for entry in folder.iterdir()] == ["claude"]
    linked = {entry.name: entry.resolve() for entry in target.iterdir() if entry.is_symlink()}
    assert linked == {name: (source / name).resolve() for name in (*slot_links.SHARED, "settings.json")}
    held = {entry.name for entry in target.iterdir() if not entry.is_symlink()}
    assert held == {slot_links.PLANS, login.CONFIG, binding.FILE}
    assert (target / slot_links.PLANS / "shared.md").resolve() == (source / slot_links.PLANS / "shared.md").resolve()
    assert json.loads((target / login.CONFIG).read_text()) == {"account": "one"}
    assert (target / login.CONFIG).stat().st_mode & 0o777 == login.PRIVATE_FILE
    record = json.loads((target / binding.FILE).read_text())
    assert record == {"home": str(target.resolve()), binding.SOURCE: str(source)}


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_rebuilt_slot_keeps_its_login_and_plans_and_hands_new_files_to_the_main_folder(
    source: Path, folder: Path
) -> None:
    target = slot_links.build(folder, source, {"account": "one"})
    (target / login.CREDENTIALS).write_text("kept")
    (target / slot_links.PLANS / "own.md").write_text("own")
    (target / "made.json").write_text("made")
    assert slot_links.build(folder, source, {"account": "two"}) == target
    assert (target / login.CREDENTIALS).read_text() == "kept"
    assert (target / login.CREDENTIALS).stat().st_mode & 0o777 == login.PRIVATE_FILE
    assert json.loads((target / login.CONFIG).read_text()) == {"account": "two"}
    own = target / slot_links.PLANS / "own.md"
    assert (own.is_symlink(), own.read_text()) == (False, "own")
    assert not (source / slot_links.PLANS / "own.md").exists()
    assert (source / "made.json").read_text() == "made"
    assert (target / "made.json").resolve() == (source / "made.json").resolve()
    assert [entry.name for entry in folder.iterdir()] == ["claude"]


@pytest.mark.feature("claude-ai-slot-links-home")
def test_an_older_copied_slot_shares_its_newer_session_files_and_is_set_aside_whole(source: Path, folder: Path) -> None:
    copied, shared = folder / "claude" / "projects", source / "projects"
    for held, name, text, changed in (
        (copied, "ended.jsonl", "slot", 100),
        (copied, "older.jsonl", "slot", 100),
        (shared, "older.jsonl", "main", 200),
        (copied, "newer.jsonl", "slot", 200),
        (shared, "newer.jsonl", "main", 100),
    ):
        held.mkdir(parents=True, exist_ok=True)
        (held / name).write_text(text)
        os.utime(held / name, (changed, changed))
    target = slot_links.build(folder, source, {})
    assert {path.name: path.read_text() for path in shared.iterdir()} == {
        "ended.jsonl": "slot",
        "older.jsonl": "main",
        "newer.jsonl": "slot",
    }
    assert (target / "projects").is_symlink()
    (aside,) = folder.glob("copy-*")
    assert {path.read_text() for path in (aside / "projects").iterdir()} == {"slot"}
