from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import doctrine, render
from scripts.swarm import operator_mail, prompt
from scripts.swarm_ledger import ledger_core
from tests.test_profile_render import world as world

ROOT = Path(__file__).resolve().parents[2]
MASTER = ROOT / "profiles/package/roles/master"
LEDGER = (
    "For a message from ledger chat or a ledger comment, answer first on that same message with "
    'agentihooks msg reply <id> "<text>", so the answer shows under his line.'
)
PANE = "Answer a message typed in the master pane in the pane only; never post it or its answer anywhere else."
CONFLICTS = (
    "first tool call: say",
    "say what you will do through",
    "keep its inbox item open until the work finishes",
    "operator's words from your pane:",
    "words typed in your pane go on the ledger",
    "relay operator words",
    "answers at once with say",
    "first ledger chat line",
    "After handling confirmed inbox work",
    "After handling a confirmed work item",
)


def assert_routes(text: str) -> None:
    text = " ".join(text.replace("`", "").split())
    assert LEDGER in text
    assert PANE in text
    assert "Keep acknowledgements and completion replies on the originating message or pane." in text
    assert (
        "An automated delivery alone never authorizes an operator reply; answer its sender and record operational proof."
        in text
    )
    assert_no_conflicts(text)


def assert_no_conflicts(text: str) -> None:
    text = " ".join(text.replace("`", "").split())
    for wrong in CONFLICTS:
        assert wrong not in text


@pytest.mark.feature("master-reply-in-place")
@pytest.mark.parametrize(
    "path",
    [
        MASTER / ".claude/rules/master-role.md",
        MASTER / ".claude/skills/swarm-master/SKILL.md",
        ROOT / "profiles/package/skills/swarm-ledger/SKILL.md",
        ROOT / "profiles/package/skills/take-master/SKILL.md",
    ],
)
def test_each_master_instruction_source_has_the_same_reply_routes(path: Path) -> None:
    assert_routes(path.read_text())


@pytest.mark.feature("master-reply-in-place")
def test_raw_master_claude_md_holds_no_conflicting_reply_route() -> None:
    assert_no_conflicts((MASTER / "CLAUDE.md").read_text())


@pytest.mark.feature("master-reply-in-place")
def test_every_installed_master_instruction_has_the_same_reply_routes(world: dict[str, Any]) -> None:
    world["install"]._save_state({})
    out = render.render_claude("master")
    assert out is not None
    assert_no_conflicts((out / "CLAUDE.md").read_text())
    assert_routes(doctrine.read(out, "rule/master-role"))
    for name in ("swarm-master", "swarm-ledger", "take-master"):
        assert_routes(doctrine.read(out, f"skill/{name}"))
    names = {path.name for path in (MASTER / ".claude/skills").iterdir() if path.is_dir()}
    for name in names | {"swarm-ledger", "take-master"}:
        directory = out / "doctrine" / "skills" / name
        assert (directory / "SKILL.md").is_file()
        for path in sorted(directory.rglob("*.md")):
            assert_no_conflicts(path.read_text())


@pytest.mark.feature("master-reply-in-place")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_master_spawn_prompt_replies_at_the_message_source(harness: str) -> None:
    text = prompt.build("sw", "/repo", "master", "master", {"id": "master", "title": "Master", "harness": harness})
    assert_routes(text)
    lines = text.splitlines()
    for line in (
        f"- {LEDGER} A reply appears under the source comment or chat line.",
        f"- {PANE}",
        "- A message that needs no work, such as a thanks, a confirmation or a reply that asks for nothing, carries "
        '--fyi: agentihooks msg send <address> --fyi "<text>", agentihooks msg reply <id> --fyi "<text>". '
        "Information closes on read or confirmed receipt. "
        "After handling a confirmed agent work item, explicitly reply or close it with where the work went; "
        "keep unresolved agent work and proof checks open.",
        "- Keep acknowledgements and completion replies on the originating message or pane.",
        "- An automated delivery alone never authorizes an operator reply; answer its sender and record operational proof.",
        '- Talk to agents with agentihooks msg send <agent name> "<text>".',
        "- When an engineer merges work that changes a page, check it in a real browser on localhost "
        "(the ledger page link agentihooks swarm sw --as master url prints) with the playwright-cmd tools, "
        "tell the operator what you saw only when answering an outstanding operator request; "
        "otherwise record the proof on the task. Then close the shared browser with browser_close.",
    ):
        assert line in lines


@pytest.mark.feature("master-reply-in-place")
def test_runtime_reply_guidance_answers_first_on_the_originating_item() -> None:
    assert "first on this same message with agentihooks msg reply <id>" in operator_mail.MASTER_RULE
    assert "under his line" in operator_mail.MASTER_RULE
    assert ledger_core.DEFAULT_CHAT_INSTRUCTIONS.startswith("First answer the inbox message")
    assert "agentihooks msg reply" in ledger_core.DEFAULT_CHAT_INSTRUCTIONS
    skill = (ROOT / "profiles/package/skills/swarm-ledger/SKILL.md").read_text()
    assert (
        "On a standalone watched ledger without an inbox, answer with `comment <item> <text>` on that same item first."
        in skill
    )
