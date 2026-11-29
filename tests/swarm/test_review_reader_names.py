from pathlib import Path

import pytest

from scripts.gates.one_push import open_refusal
from scripts.gates.subagents import READERS
from scripts.swarm import prompt

ENGINEER = "engineer@a1b2c3-0003"
SKILL = Path(__file__).resolve().parents[2] / "profiles/package/roles/engineer/.claude/skills/swarm-engineer/SKILL.md"


def _review_step(kind: str) -> str:
    task = {"id": "t3", "title": "Build it", "kind": kind}
    lines = prompt.build("sw", "/repo", "eng", ENGINEER, task).splitlines()
    return next(line for line in lines if line.startswith("4. ") and "review per the dev-cycle skill" in line)


def _skill_review() -> str:
    return SKILL.read_text().split("\n## Review\n", 1)[1].split("\n## ", 1)[0]


@pytest.mark.feature("review-reader-names")
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_the_engineer_spawn_review_step_names_every_counted_reader(kind: str) -> None:
    step = _review_step(kind)

    assert [reader for reader in READERS if reader not in step] == []


@pytest.mark.feature("review-reader-names")
def test_the_one_push_refusal_names_every_counted_reader() -> None:
    refusal = open_refusal("sw", list(READERS), "")

    assert [reader for reader in READERS if reader not in refusal] == []


@pytest.mark.feature("review-reader-names")
def test_the_packaged_engineer_skill_review_names_every_counted_reader() -> None:
    review = _skill_review()

    assert [reader for reader in READERS if reader not in review] == []
