"""The packaged toolbelt rules stay within their character budget and point at the toolbelt skill."""

from pathlib import Path

import pytest

from tests.test_package_swarm_skills import test_swarm_skills_pass_the_skill_gate as skill_gate

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
RULE = PACKAGE / "rules" / "agentihooks-toolbelt.md"
START = PACKAGE / "skills" / "agentihooks-toolbelt" / "reference" / "start-rules.md"
SKILL = PACKAGE / "skills" / "agentihooks-toolbelt" / "SKILL.md"
BUDGET = 2000
ALWAYS_ON = (
    "`ENFORCEMENT` blocks are operative",
    "condition deny is a hard boundary",
    "root cause is proven with evidence",
    "Worker lanes (engineer, ci, planner, dispatcher, reviewer) skip conditions (`condition_set`, `condition_clear`).",
    "`QUOTA HANDOFF REQUIRED`",
    "close every item with where its work went",
)


def test_the_toolbelt_rule_fits_its_budget() -> None:
    assert len(RULE.read_text(encoding="utf-8")) <= BUDGET
    assert len(START.read_text(encoding="utf-8")) <= BUDGET


def test_the_toolbelt_rule_names_the_toolbelt_skill() -> None:
    assert "`agentihooks-toolbelt` skill" in START.read_text(encoding="utf-8")


@pytest.mark.parametrize("directive", ALWAYS_ON)
def test_the_toolbelt_rule_keeps_each_always_on_directive(directive: str) -> None:
    assert " ".join(directive.split()) in " ".join(START.read_text(encoding="utf-8").split())


def test_the_toolbelt_skill_passes_the_skill_gate() -> None:
    skill_gate(SKILL.parent.name)
