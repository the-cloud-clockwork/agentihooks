"""The packaged texts tell a session how a plan reaches a ledger and that no session creates one on its own."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
TOOLBELT = PACKAGE / "skills" / "agentihooks-toolbelt" / "reference" / "start-rules.md"


def test_the_toolbelt_rule_bars_automatic_creation() -> None:
    rule = TOOLBELT.read_text(encoding="utf-8")
    section = rule.split("## Swarm, small ledger or nothing", 1)[1].split("\n## ", 1)[0]
    assert "No session creates a ledger or starts a swarm on its own" in section
    assert "gets no directive and" in section
    assert "keeps its ledger duties" in section


@pytest.mark.parametrize(
    "path",
    [TOOLBELT, PACKAGE / "skills" / "init-swarm" / "SKILL.md", PACKAGE / "roles" / "master" / "role-sections.md"],
)
def test_the_doctrine_names_plan_ingest(path: Path) -> None:
    assert "agentihooks plan ingest" in path.read_text(encoding="utf-8")
