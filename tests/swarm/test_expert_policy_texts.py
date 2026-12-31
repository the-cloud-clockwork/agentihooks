from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
VARIABLES = ("AGENTIHOOKS_EXPERT_EFFORT_MAX", "AGENTIHOOKS_EXPERT_AGENT_CAP")
LIMITS = "at most two in a swarm, one hard task each"
WORDS = {
    "manifestos/DEVELOPMENT-MANIFESTO.md": (
        "After one hour blocked, it launches an expert at high at most to fix it.",
    ),
    "roles/master/.claude/rules/master-role.md": (
        "After one hour blocked you launch an expert at high at most to fix it",
        LIMITS,
    ),
    "roles/master/.claude/skills/swarm-master/SKILL.md": (
        "After one hour blocked on one category, launch an expert at high at most to fix it",
        "its experts run at high at most",
        LIMITS,
        *VARIABLES,
    ),
    "skills/agentihooks-toolbelt/SKILL.md": ("experts run at high at most", LIMITS, *VARIABLES),
    "skills/launch-troubleshooting-crew/SKILL.md": ("launch an expert at high at most to fix it", LIMITS, *VARIABLES),
}
RETIRED = ("expert at xhigh", "experts run at xhigh")


def _text(page: str) -> str:
    return " ".join((PACKAGE / page).read_text().replace("`", "").split())


@pytest.mark.unit
@pytest.mark.feature("expert-cap-and-effort-by-variable")
@pytest.mark.parametrize("page", WORDS)
def test_package_text_holds_experts_at_high_two_in_a_swarm_for_one_task(page: str) -> None:
    text = _text(page)
    assert [words for words in WORDS[page] if words not in text] == []
    assert [words for words in RETIRED if words in text] == []


@pytest.mark.unit
@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_the_operators_quoted_order_in_the_golden_rules_stays_as_he_typed_it() -> None:
    assert "Now launch a lineage agent in xhigh effort" in _text("roles/master/.claude/rules/golden-rules.md")
