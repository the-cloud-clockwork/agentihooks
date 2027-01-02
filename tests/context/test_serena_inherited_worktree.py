import json
from pathlib import Path

import pytest

from hooks.context.serena_edit_guard import check
from hooks.hook_manager import BlockAction
from scripts.swarm_ledger import ledger_link
from scripts.swarm_ledger.api.client import export_file

FEATURE = "inherited-worktree-python-deletion"


@pytest.fixture
def inherited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "worktrees"))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@323133-18495")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "test-swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "inherited-task")
    monkeypatch.setattr("hooks.config.SERENA_EDIT_GUARD_ENABLED", True)
    primary = tmp_path / "repo"
    (primary / ".git").mkdir(parents=True)
    (primary / "mod.py").write_text("x = 1\n")
    root = tmp_path / "worktrees" / "repo" / "engineer-323133-18492"
    root.mkdir(parents=True)
    admin = primary / ".git" / "worktrees" / root.name
    admin.mkdir(parents=True)
    (admin / "HEAD").write_text("ref: refs/heads/engineer-323133-18492\n")
    (root / ".git").write_text(f"gitdir: {admin}\n")
    (root / "mod.py").write_text("x = 1\n")
    import os

    record = export_file(ledger_link.base(dict(os.environ), "test-swarm"), "test-swarm")
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps(
            {
                "generation": 1,
                "state": {
                    "tasks": [
                        {
                            "id": "inherited-task",
                            "claimed_by": "engineer@323133-18495",
                            "state": "claimed",
                            "branch": "engineer-323133-18492",
                        }
                    ]
                },
            }
        )
    )
    return primary, root, record


def deletion(primary: Path, root: Path) -> None:
    check({"tool_name": "Bash", "cwd": str(primary), "tool_input": {"command": f"git -C {root} rm mod.py"}})


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_successor_deletes_in_the_recorded_task_worktree(inherited: tuple[Path, Path, Path]) -> None:
    primary, root, _ = inherited
    deletion(primary, root)


@pytest.mark.feature("inherited-worktree-python-deletion")
@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "another-task"),
        ("claimed_by", "engineer@323133-18496"),
        ("branch", "another-branch"),
        ("state", "done"),
        ("branch", "dev"),
    ],
)
def test_other_task_or_session_stays_refused(
    inherited: tuple[Path, Path, Path],
    field: str,
    value: str,
) -> None:
    primary, root, record = inherited
    data = json.loads(record.read_text())
    data["state"]["tasks"][0][field] = value
    record.write_text(json.dumps(data))
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(primary, root)


@pytest.mark.feature("inherited-worktree-python-deletion")
@pytest.mark.parametrize("content", ["", "{", "[]", '{"generation":1,"state":{"tasks":[null]}}'])
def test_unreadable_task_record_refuses(
    inherited: tuple[Path, Path, Path],
    content: str,
) -> None:
    primary, root, record = inherited
    record.write_text(content)
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(primary, root)


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_primary_checkout_stays_refused(inherited: tuple[Path, Path, Path]) -> None:
    primary, root, _ = inherited
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(root, primary)


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_another_worktree_stays_refused(inherited: tuple[Path, Path, Path]) -> None:
    primary, root, _ = inherited
    other = root.with_name("engineer-323133-18496")
    other.mkdir()
    admin = primary / ".git" / "worktrees" / other.name
    admin.mkdir()
    (admin / "HEAD").write_text("ref: refs/heads/another-task\n")
    (other / ".git").write_text(f"gitdir: {admin}\n")
    (other / "mod.py").write_text("x = 1\n")
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(primary, other)


def _foreign_worktree(primary: Path, inherited: Path) -> Path:
    other = inherited.with_name("engineer-323133-18496")
    other.mkdir()
    admin = primary / ".git" / "worktrees" / other.name
    admin.mkdir()
    (admin / "HEAD").write_text("ref: refs/heads/another-task\n")
    (other / ".git").write_text(f"gitdir: {admin}\n")
    (other / "mod.py").write_text("x = 1\n")
    return other


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_parent_steps_cannot_reach_another_task(inherited: tuple[Path, Path, Path]) -> None:
    primary, root, _ = inherited
    other = _foreign_worktree(primary, root)
    escaped = root / ".." / other.name
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(primary, escaped)


@pytest.mark.feature("inherited-worktree-python-deletion")
@pytest.mark.parametrize("destination", ["primary", "foreign"])
def test_links_cannot_reach_main_or_another_worktree(
    inherited: tuple[Path, Path, Path],
    destination: str,
) -> None:
    primary, root, _ = inherited
    target = primary if destination == "primary" else _foreign_worktree(primary, root)
    link = root / "outside"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(root, link)


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_primary_on_the_recorded_branch_is_still_refused(inherited: tuple[Path, Path, Path]) -> None:
    primary, root, _ = inherited
    (primary / ".git" / "HEAD").write_text(f"ref: refs/heads/{root.name}\n")
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(root, primary)


@pytest.mark.feature("inherited-worktree-python-deletion")
def test_a_record_for_a_task_the_session_no_longer_holds_is_refused(
    inherited: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary, root, _ = inherited
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "next-task")
    with pytest.raises(BlockAction, match="another checkout"):
        deletion(primary, root)
