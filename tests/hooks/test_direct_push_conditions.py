"""A condition file in a repository whose dev takes a direct push is never staged: no pull request reviews it."""

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.context import conditions

pytestmark = pytest.mark.unit

SID = "direct-push-conditions-proof"
CONDITION = ".claude/conditions/pre-bash-proof.sh"
WRITES = [
    ("Write", {"file_path": CONDITION}),
    ("Edit", {"file_path": f"profiles/anton/{CONDITION}"}),
    ("Write", {"file_path": "profiles/package/conditions/pre-bash-proof.sh"}),
    ("Bash", {"command": f"touch {CONDITION}"}),
    ("Bash", {"command": f"rm {CONDITION}"}),
    ("Bash", {"command": f"echo exit >> {CONDITION}"}),
]


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], str]:
    monkeypatch.setattr(conditions, "_requested_on_task", lambda session_id: False)

    def build(name: str) -> str:
        root = tmp_path / name
        root.mkdir()
        for args in (
            ("init", "-q", "-b", "dev"),
            (
                "-c",
                "user.name=Proof",
                "-c",
                "user.email=proof@example.test",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "x",
            ),
            ("remote", "add", "origin", f"git@github.com:acme/{name}.git"),
            ("checkout", "-q", "-b", "feat"),
        ):
            subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
        return str(root)

    return build


@pytest.mark.feature("direct-push-condition-writes")
@pytest.mark.parametrize("name", sorted(conditions.DIRECT_PUSH))
@pytest.mark.parametrize("tool, call", WRITES)
def test_a_condition_write_there_needs_the_operators_words(
    checkout: Callable[[str], str], name: str, tool: str, call: dict[str, Any]
) -> None:
    root = checkout(name)

    assert conditions.write_guard(tool, call, SID, root) == conditions.GATE_MESSAGE
    conditions.arm_gate(SID)
    assert conditions.write_guard(tool, call, SID, root) is None


@pytest.mark.feature("direct-push-condition-writes")
@pytest.mark.parametrize("tool, call", WRITES)
def test_the_same_write_on_another_repositorys_feature_branch_passes(
    checkout: Callable[[str], str], tool: str, call: dict[str, Any]
) -> None:
    assert conditions.write_guard(tool, call, SID, checkout("project")) is None


@pytest.mark.feature("direct-push-condition-writes")
def test_a_checkout_whose_origin_cannot_be_read_is_held(
    checkout: Callable[[str], str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conditions, "_origin_url", lambda repo: None)
    assert conditions.write_guard(*WRITES[0], SID, checkout("project")) == conditions.GATE_MESSAGE


@pytest.mark.feature("direct-push-condition-writes")
@pytest.mark.parametrize(
    "command",
    [
        f"git add {CONDITION}",
        f"git add {CONDITION} && git commit -m proof && git push origin HEAD:dev",
        f"git diff -- {CONDITION}",
        f"cat {CONDITION}",
        f"grep -n exit {CONDITION}",
    ],
)
def test_reading_committing_and_pushing_the_file_is_not_held(checkout: Callable[[str], str], command: str) -> None:
    assert conditions.write_guard("Bash", {"command": command}, SID, checkout("agentihooks")) is None
