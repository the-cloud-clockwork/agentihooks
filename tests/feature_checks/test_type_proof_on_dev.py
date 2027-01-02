"""A type proof started on dev after a landing grades the tree, and a branch head already on dev stays refused."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_prepush import type_proof
from scripts.feature_checks import shipped_file, type_proof_on_dev
from scripts.swarm import fresh_proof, prompt

pytestmark = pytest.mark.unit

CHECK = "type-proof-on-dev"
REFUSAL = "Refuse a head that is already on dev"
TREE = "Hold the strict type checker's whole tree errors to its own baseline"
BASE = "Check out dev's grader and the merge base with dev"
KEPT = "Refuse a check step dropped or silenced without a record"
ON_DEV = "github.ref == 'refs/heads/dev'"


def _steps() -> dict[str, dict[str, Any]]:
    workflow = yaml.safe_load(shipped_file.kept(type_proof_on_dev.WORKFLOW))
    return {step.get("name", ""): step for step in workflow["jobs"]["branch-type-gate"]["steps"]}


@pytest.mark.parametrize(("on_dev", "code"), [("true", 0), ("false", 1), ("", 1)])
@pytest.mark.feature("type-proof-on-dev")
def test_only_a_run_of_dev_takes_a_head_that_is_already_on_dev(tmp_path: Path, on_dev: str, code: int) -> None:
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "dev"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/dev", "HEAD"], check=True)
    step = _steps()[REFUSAL]
    env = {**os.environ, "ON_DEV": on_dev}
    assert subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env).returncode == code
    assert step["env"] == {"ON_DEV": f"${{{{ {ON_DEV} }}}}"}


@pytest.mark.feature("type-proof-on-dev")
def test_a_run_of_dev_grades_the_whole_tree_and_a_branch_does_not() -> None:
    step = _steps()[TREE]
    assert (step["if"], step["run"]) == (ON_DEV, "python -m scripts.type_gate --tree")


@pytest.mark.feature("type-proof-on-dev")
def test_dropped_check_steps_are_read_only_once_the_base_tree_stands() -> None:
    steps = _steps()
    assert steps[BASE]["id"] == "base"
    assert steps[KEPT]["if"] == "${{ !cancelled() && steps.base.outcome == 'success' }}"


@pytest.mark.parametrize("proof", ["type-gate", "landing"])
@pytest.mark.feature("type-proof-on-dev")
def test_a_green_run_of_dev_proves_no_branch(proof: str) -> None:
    push = type_proof.Push(("owner", "repo"), "head", "tree", "branch", True)
    green = {"nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}

    def run(branch: str) -> dict[str, Any]:
        suite = {"branch": {"name": branch}, "commit": {"tree": {"oid": "tree"}}}
        return {"url": branch, "checkSuite": {**suite, "checkRuns": green, "landingChecks": green}}

    assert type_proof.newest([run("dev")], push, proof) == ("no", "")
    assert type_proof.newest([run("dev"), run("branch")], push, proof) == ("green", "branch")


@pytest.mark.feature("type-proof-on-dev")
def test_an_engineer_is_told_that_the_push_starts_the_checks_on_dev() -> None:
    said = "the push itself starts the type gate and the tests of what changed on dev, so start no proof there by hand"
    assert said in "\n".join(prompt.code_steps("me", "led", "name", "phase"))


@pytest.mark.feature("type-proof-on-dev")
def test_the_registered_check_holds_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS[CHECK]() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    ("now", "before"),
    [
        ('[[ "$ON_DEV" != true ]] && ', ""),
        ('"$ON_DEV" != true', '"$ON_DEV" == never'),
        (f"        if: {ON_DEV}\n        run: python -m scripts.type_gate --tree", "        run: exit 0"),
        ("!cancelled() && steps.base.outcome == 'success'", "!cancelled()"),
    ],
    ids=["dev-refused", "branch-taken", "no-tree", "no-base"],
)
@pytest.mark.feature("type-proof-on-dev")
def test_the_registered_check_fails_once_a_part_is_taken_back(
    monkeypatch: pytest.MonkeyPatch, now: str, before: str
) -> None:
    text = shipped_file.kept(type_proof_on_dev.WORKFLOW)
    assert text.count(now) == 1

    def planted(_: str) -> str:
        return text.replace(now, before)

    monkeypatch.setattr(shipped_file, "kept", planted)
    assert type_proof_on_dev.graded() is False


@pytest.mark.feature("type-proof-on-dev")
def test_the_registered_check_fails_once_a_run_of_dev_proves_a_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(type_proof, "newest", lambda *_: ("green", "dev"))
    assert type_proof_on_dev.graded() is False
