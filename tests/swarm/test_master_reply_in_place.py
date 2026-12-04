from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import render
from scripts.swarm import prompt
from tests.test_profile_render import world as world

ROOT = Path(__file__).resolve().parents[2]
MASTER = ROOT / "profiles/package/roles/master"
LEDGER = (
    "For a message from ledger chat or a ledger comment, answer first on that same message with "
    'agentihooks msg reply <id> "<text>", so the answer shows under his line.'
)
PANE = "Answer a message typed in the master pane in the pane only; never post it or its answer to the ledger."
CONFLICTS = (
    "first tool call: say",
    "say what you will do through",
    "keep its inbox item open until the work finishes",
    "operator's words from your pane:",
    "words typed in your pane go on the ledger",
    "relay operator words",
    "answers at once with say",
    "first ledger chat line",
)


def assert_routes(text: str) -> None:
    text = " ".join(text.replace("`", "").split())
    assert LEDGER in text
    assert PANE in text
    assert_no_conflicts(text)


def assert_no_conflicts(text: str) -> None:
    text = " ".join(text.replace("`", "").split())
    for wrong in CONFLICTS:
        assert wrong not in text


@pytest.mark.feature("master-reply-in-place")
@pytest.mark.parametrize(
    "path",
    [
        MASTER / "CLAUDE.md",
        MASTER / ".claude/rules/master-role.md",
        MASTER / ".claude/skills/swarm-master/SKILL.md",
        ROOT / "profiles/package/skills/swarm-ledger/SKILL.md",
        ROOT / "profiles/package/skills/take-master/SKILL.md",
    ],
)
def test_each_master_instruction_source_has_the_same_reply_routes(path: Path) -> None:
    assert_routes(path.read_text())


@pytest.mark.feature("master-reply-in-place")
def test_every_installed_master_instruction_has_the_same_reply_routes(world: dict[str, Any]) -> None:
    world["install"]._save_state({})
    out = render.render_claude("master")
    assert out is not None
    assert_routes((out / "CLAUDE.md").read_text())
    for name in ("swarm-master", "swarm-ledger", "take-master"):
        assert_routes((out / "skills" / name / "SKILL.md").read_text())
    names = {path.name for path in (MASTER / ".claude/skills").iterdir() if path.is_dir()}
    for name in names | {"swarm-ledger", "take-master"}:
        directory = out / "skills" / name
        assert (directory / "SKILL.md").is_file()
        for path in sorted(directory.rglob("*.md")):
            assert_no_conflicts(path.read_text())


@pytest.mark.feature("master-reply-in-place")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_master_spawn_prompt_replies_at_the_message_source(harness: str) -> None:
    text = prompt.build("sw", "/repo", "master", "master", {"id": "master", "title": "Master", "harness": harness})
    assert_routes(text)
