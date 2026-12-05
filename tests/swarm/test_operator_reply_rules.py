from pathlib import Path

import pytest

from scripts.swarm_ledger import ledger_core

ROOT = Path(__file__).resolve().parents[2]
RULES = (
    "docs/pillars/swarm.md",
    "profiles/package/skills/agentihooks-toolbelt/SKILL.md",
    "profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md",
    "scripts/swarm/prompt.py",
)


def flat(path: str) -> str:
    return " ".join((ROOT / path).read_text(encoding="utf-8").replace("'", " ").replace('"', " ").split())


@pytest.mark.feature("operator-reply-rules-name-the-thread")
@pytest.mark.parametrize("path", RULES)
def test_no_rule_sends_a_reply_to_the_operator_to_page_chat(path: str) -> None:
    text = flat(path)
    for wrong in ("posted on the page chat", "posted on the ledger page chat", "shows on the page chat"):
        assert wrong not in text
    assert "comment or chat line" in text


@pytest.mark.feature("operator-reply-rules-name-the-thread")
def test_the_watch_reply_rules_answer_with_msg_reply_under_his_line() -> None:
    rules = ledger_core.DEFAULT_CHAT_INSTRUCTIONS
    assert "msg reply" in rules and "ledger say" not in rules and "under his comment" in rules
