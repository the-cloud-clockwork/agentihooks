import re
from pathlib import Path

import pytest
import yaml

from scripts.routing import reservation

ROOT = Path(__file__).resolve().parents[1]
RULE = ROOT / ".semgrep" / "features" / "slot-rule-docs.yml"
PAGES = (
    "docs/pillars/load-balancing.md",
    "docs/pillars/swarm.md",
    "docs/pillars/hives.md",
    "docs/reference/account-login.md",
    "docs/reference/configuration.md",
    "docs/reference/cli-commands.md",
    "CLAUDE.md",
    "profiles/package/roles/master/CLAUDE.md",
    "profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md",
    "profiles/package/skills/agentihooks-toolbelt/SKILL.md",
)


@pytest.mark.feature("slot-rule-docs")
def test_the_rule_reads_every_page_that_states_the_slot_rule() -> None:
    rule = yaml.safe_load(RULE.read_text())["rules"][0]
    assert {path for path in rule["paths"]["include"] if path.startswith("/")} == {f"/{page}" for page in PAGES}


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.feature("slot-rule-docs")
def test_no_page_states_a_retired_slot_rule(page: str) -> None:
    rule = yaml.safe_load(RULE.read_text())["rules"][0]
    text = (ROOT / page).read_text()
    found = [
        f"line {text.count(chr(10), 0, match.start()) + 1}: {match[0]}"
        for each in rule["pattern-either"]
        for match in re.finditer(each["pattern-regex"], text)
    ]
    assert found == []


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.feature("slot-rule-docs")
def test_every_page_states_the_slot_rule_with_the_values_of_the_code(page: str) -> None:
    text = " ".join((ROOT / page).read_text().split())
    for fact in (
        "Every Claude master",
        "claude ai login",
        f"{reservation.WORKER_WEEK_LEFT:.0f}% of the week left",
        f"{reservation.MASTER_LEAVES:.0f}% of its week",
    ):
        assert fact in text, fact


@pytest.mark.feature("slot-rule-docs")
def test_the_account_page_quotes_the_refusal_a_worker_gets() -> None:
    assert reservation.WORKER_REASON in (ROOT / PAGES[0]).read_text()
