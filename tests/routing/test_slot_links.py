"""The config folder of a claude ai slot, built straight from the folder it links to."""

import json
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.profiles import binding
from scripts.routing import slot_links

ACCOUNT = {"oauthAccount": {"emailAddress": "slot@example.com"}}
GRANT = '{"claudeAiOauth": {}}'


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A main folder with a settings file, a policy file of its own account and one plan."""
    main = tmp_path / "main"
    (main / slot_links.PLANS).mkdir(parents=True)
    (main / slot_links.PLANS / "main.md").write_text("main plan")
    (main / "settings.json").write_text("{}")
    (main / "policy-limits.json").write_text("{}")
    return main


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_new_slot_links_the_main_folder_and_keeps_its_own_account(tmp_path: Path, source: Path) -> None:
    folder = tmp_path / "slot"
    folder.mkdir()
    built = slot_links.build(folder, source, ACCOUNT)

    assert built == folder / "claude"
    assert (built / "settings.json").readlink() == source / "settings.json"
    assert not (built / "policy-limits.json").exists()
    assert all((built / name).resolve() == source / name for name in slot_links.SHARED)
    assert not (built / slot_links.PLANS).is_symlink()
    assert (built / slot_links.PLANS / "main.md").read_text() == "main plan"
    assert json.loads((built / login.CONFIG).read_text()) == ACCOUNT
    assert json.loads((built / binding.FILE).read_text()) == {"home": str(built), binding.SOURCE: str(source)}
    assert not (folder / "staging").exists()


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_rebuilt_slot_keeps_its_login_and_its_plan_and_moves_a_session_file_to_the_main_folder(
    tmp_path: Path, source: Path
) -> None:
    folder = tmp_path / "slot"
    folder.mkdir()
    first = slot_links.build(folder, source, ACCOUNT)
    (first / login.CREDENTIALS).write_text(GRANT)
    (first / slot_links.PLANS / "slot.md").write_text("slot plan")
    (first / "history.jsonl").write_text("line")

    built = slot_links.build(folder, source, ACCOUNT)

    grant = built / login.CREDENTIALS
    assert grant.read_text() == GRANT
    assert grant.stat().st_mode & 0o777 == login.PRIVATE_FILE
    assert (built / slot_links.PLANS / "slot.md").read_text() == "slot plan"
    assert not (source / slot_links.PLANS / "slot.md").exists()
    assert (source / "history.jsonl").read_text() == "line"
    assert (built / "history.jsonl").readlink() == source / "history.jsonl"
    assert [entry.name for entry in folder.iterdir()] == ["claude"]
