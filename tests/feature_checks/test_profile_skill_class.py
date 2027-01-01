"""The fresh session check that a rendered profile skill names the agent class as mandatory."""

from pathlib import Path

import pytest

from scripts.feature_checks import profile_skill_class
from scripts.swarm import fresh_proof

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = (ROOT / "profiles" / "package" / "skills" / profile_skill_class.SKILL / "SKILL.md").read_text()


def home(folder: Path, text: str, place: str = "skills") -> Path:
    skill = folder / place / profile_skill_class.SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(text)
    return folder


@pytest.mark.feature("agent-class-count")
def test_the_registered_check_passes_on_this_package() -> None:
    assert fresh_proof.CHECKS["agent-class-in-profile-skill"]() is True


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize("place", ["skills", "doctrine/skills"])
def test_the_shipped_skill_is_read_where_either_kind_of_home_keeps_it(tmp_path: Path, place: str) -> None:
    assert profile_skill_class.told(home(tmp_path, SHIPPED, place)) is True


@pytest.mark.feature("agent-class-count")
@pytest.mark.parametrize(
    ("words", "instead"),
    [
        ("requires its own `otel.agent_class`", "may carry an `otel.agent_class`"),
        ("use `command.yml`", "need nothing"),
        ("declare no class", "declare a class"),
        ("  agent_class: engineer\n", ""),
        ("agent_class: engineer", "agent_class: Tax Runner"),
        (
            "check rejects a missing class. The agent still starts and counts under its swarm\nlane, else as `unclassified`.",
            "check rejects a missing class, while an agent still starts as `unclassified`.",
        ),
        ("under its swarm\nlane, else as", "as"),
        (", else as `unclassified`", ""),
    ],
)
def test_the_check_fails_once_the_skill_drops_a_part_of_the_rule(tmp_path: Path, words: str, instead: str) -> None:
    assert words in SHIPPED
    assert profile_skill_class.told(home(tmp_path, SHIPPED.replace(words, instead))) is False


@pytest.mark.feature("agent-class-count")
def test_the_check_fails_on_a_home_without_the_skill(tmp_path: Path) -> None:
    assert profile_skill_class.told(tmp_path) is False
