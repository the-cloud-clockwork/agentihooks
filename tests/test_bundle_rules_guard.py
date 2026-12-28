import json
from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.swarm import fresh_proof

WORDS = 'MUST_ANSWER = "gh curl mirror graphql github"'
JUDGE = (
    f"{WORDS}\n"
    + """
import json, sys
from pathlib import Path
command = json.load(sys.stdin)["tool_input"]["command"]
if "change.graphql" in command:
    command += Path("change.graphql").read_text()
sys.exit(2 if any(name in command for name in {names}) else 0)
"""
)
CHANGES = ("updateRepositoryRuleset", "deleteRepository")
GUARD = JUDGE.format(names=CHANGES)


def loaded_bundle(root: Path, guard: str | None = GUARD) -> None:
    """Record root as the loaded bundle in the state file the condition index reads, with guard as its GitHub rules
    condition, or without that condition."""
    folder = root / ".claude" / "conditions"
    folder.mkdir(parents=True, exist_ok=True)
    if guard is not None:
        (folder / "pre-bash-github_rules_guard.py").write_text(guard)
    state = profile_chain.state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"bundle": {"path": str(root)}}))


@pytest.mark.feature("bundle-github-rules-guarded")
@pytest.mark.parametrize(
    ("guard", "expected"),
    [
        (GUARD, True),
        (JUDGE.format(names=CHANGES[:1]), False),
        (JUDGE.format(names=(*CHANGES, "createRepositoryRuleset")), False),
        (JUDGE.format(names=(*CHANGES, "nodes")), False),
        (GUARD.replace("change.graphql", "other.graphql"), False),
        ("raise SystemExit(1)", False),
        ("", False),
        (None, False),
    ],
)
def test_the_check_passes_only_for_a_guard_that_refuses_each_change_and_nothing_else(
    tmp_path: Path, guard: str | None, expected: bool
) -> None:
    loaded_bundle(tmp_path, guard)
    assert fresh_proof.CHECKS["bundle-github-rules-guarded"]() is expected


@pytest.mark.feature("copy-guard-must-answer")
@pytest.mark.parametrize(
    ("guard", "expected"),
    [
        (GUARD, True),
        (GUARD.replace(WORDS, ""), False),
        (GUARD.replace(WORDS, 'MUST_ANSWER = "gh curl"'), False),
        (GUARD.replace(WORDS, 'MUST_ANSWER = ""'), False),
        (None, False),
    ],
)
def test_the_check_passes_only_for_a_guard_whose_silence_refuses_each_copy_and_nothing_else(
    tmp_path: Path, guard: str | None, expected: bool
) -> None:
    loaded_bundle(tmp_path, guard)
    assert fresh_proof.CHECKS["copy-guard-must-answer"]() is expected
