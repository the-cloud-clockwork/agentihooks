from pathlib import Path

import pytest

from scripts.gates.subagents import READERS
from scripts.swarm import prompt
from tests.gates.test_one_push import ME, bash, gate, state
from tests.gates.test_one_push import tree as one_push_tree

tree = one_push_tree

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
    assert (
        "one critic sub agent, launched with the exact name standards-reader, reads the diff once; it never edits and "
        "sends every finding back to you; fix each finding in a next push, with no second round. "
        "The Claude Code gate that opens a pull request asks for one reader, named standards-reader or spec-reader. "
    ) in step


@pytest.mark.feature("review-reader-names")
def test_the_one_push_refusal_names_every_reader_it_accepts(tree: Path, tmp_path: Path) -> None:
    decision = gate().decide(bash("gh pr create --base dev", tree), ME, state(tmp_path))

    assert not decision.allowed
    assert f"launch one reader sub-agent, named {' or '.join(READERS)}, on the committed diff" in decision.reason


@pytest.mark.feature("review-reader-names")
def test_the_packaged_engineer_skill_review_names_every_counted_reader() -> None:
    review = _skill_review()

    assert [reader for reader in READERS if f"`{reader}`" not in review] == []
