"""A push that deletes a skill waits until no linked local profile lists it."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_prepush

GRADER = "scripts/ci_prepush/deleted_skills.py"
SKILL = "profiles/package/skills/fold-tasks/SKILL.md"
ROLE_SKILL = "profiles/package/roles/master/.claude/skills/old-loop/SKILL.md"


def _git(root: Path, *args: str) -> str:
    named = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    return subprocess.run(["git", "-C", str(root), *named, *args], capture_output=True, text=True, check=True).stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def push(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "dev")
    for name in (GRADER, SKILL, ROLE_SKILL, "profiles/package/skills/fold-tasks/run.sh"):
        _write(root / name, "one\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "branch", "base")
    return root


def _planned(root: Path, tmp_path: Path) -> list[list[str]]:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "push")
    grade = tmp_path / "grade"
    grade.mkdir()
    return [command for name, command in ci_prepush.plan(root, "base", grade) if name == "deleted skills"]


@pytest.mark.feature("prepush-deleted-skills")
def test_a_push_that_deletes_or_renames_a_skill_plans_the_check_with_each_name(push: Path, tmp_path: Path) -> None:
    (push / ROLE_SKILL).unlink()
    (push / "profiles/package/skills/fold-tasks").rename(push / "profiles/package/skills/fold-notes")

    module = "scripts.ci_prepush.deleted_skills"
    assert _planned(push, tmp_path) == [[sys.executable, "-m", module, "fold-tasks", "old-loop"]]


@pytest.mark.feature("prepush-deleted-skills")
@pytest.mark.parametrize("gone", ["profiles/package/skills/fold-tasks/run.sh", GRADER])
def test_a_push_that_deletes_no_skill_or_holds_no_check_plans_nothing(push: Path, tmp_path: Path, gone: str) -> None:
    (push / gone).unlink()
    if gone == GRADER:
        (push / SKILL).unlink()

    assert _planned(push, tmp_path) == []


@pytest.mark.feature("prepush-deleted-skills")
@pytest.mark.parametrize(("status", "steps"), [("watching", 1), ("kept", 1), ("retired", 0)])
def test_a_retired_deleted_skills_hold_plans_no_step(
    push: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, steps: int
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    redis.set(f"{hold_expiry.KEY}:{ci_prepush.DELETED_SKILL_HOLD}", f'{{"status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    (push / SKILL).unlink()

    assert len(_planned(push, tmp_path)) == steps


@pytest.fixture
def linked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    from hooks.context import profile_chain

    for name in ("AGENTIHOOKS_BUNDLE_PATH", "AGENTIHOOKS_SHARED_BUNDLE_PATH", "AGENTIHOOKS_USER_BUNDLE_PATH"):
        monkeypatch.delenv(name, raising=False)
    bundle, alone = tmp_path / "bundle", tmp_path / "alone"
    _write(bundle / "profiles" / "lead" / "profile.yml", "name: lead\ndisclosure:\n  skills: [fold-tasks]\n")
    _write(bundle / "profiles" / "calm" / "profile.yml", "name: calm\n")
    _write(bundle / ".claude" / "skills" / "fold-notes" / "SKILL.md", "---\nname: fold-notes\n---\n")
    _write(alone / "profile.yml", "name: alone\ndisclosure:\n  skills: [fold-tasks, handoff]\n")
    state: dict[str, Any] = {
        "bundle": {"path": str(bundle)},
        "linked_profiles": [{"name": "alone", "path": str(alone)}],
    }
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    return {"bundle": bundle, "alone": alone}


@pytest.mark.feature("prepush-deleted-skills")
def test_the_check_refuses_and_names_every_linked_profile_that_lists_the_skill(
    linked: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_prepush import deleted_skills

    assert deleted_skills.main(["fold-tasks"]) == 1

    refused = [line for line in capsys.readouterr().out.splitlines() if line.startswith("::error::")]
    assert len(refused) == 2
    for line, manifest in zip(refused, (linked["alone"], linked["bundle"] / "profiles" / "lead")):
        assert str(manifest / "profile.yml") in line
        assert "fold-tasks" in line and "nearest: fold-notes" in line


@pytest.mark.feature("prepush-deleted-skills")
def test_the_check_passes_when_no_linked_profile_misses_the_skill(
    linked: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_prepush import deleted_skills

    assert deleted_skills.main(["old-loop"]) == 0
    for folder in (linked["bundle"], linked["alone"]):
        _write(folder / ".claude" / "skills" / "fold-tasks" / "SKILL.md", "---\nname: fold-tasks\n---\n")
    assert deleted_skills.main(["fold-tasks"]) == 0
    assert "::error::" not in capsys.readouterr().out


@pytest.mark.feature("prepush-deleted-skills")
def test_the_check_passes_on_a_host_with_nothing_linked(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import profile_chain
    from scripts.ci_prepush import deleted_skills

    for name in ("AGENTIHOOKS_BUNDLE_PATH", "AGENTIHOOKS_SHARED_BUNDLE_PATH", "AGENTIHOOKS_USER_BUNDLE_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(profile_chain, "read_state", dict)
    assert deleted_skills.main(["fold-tasks"]) == 0
