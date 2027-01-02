import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch


def _tree(base: Path, primary: Path, name: str) -> Path:
    root = base / "repo" / name
    root.mkdir(parents=True)
    admin = primary / ".git" / "worktrees" / name
    admin.mkdir(parents=True)
    (admin / "HEAD").write_text(f"ref: refs/heads/{name}\n")
    (root / ".git").write_text(f"gitdir: {admin}\n")
    (root / "mod.py").write_text("x = 1\n")
    return root


def _payload(session: Path, target: Path) -> dict[str, Any]:
    return {"tool_name": "Bash", "cwd": str(session), "tool_input": {"command": f"git -C {target} rm mod.py"}}


def _refused(payload: dict[str, Any]) -> bool:
    from hooks.context import serena_edit_guard
    from hooks.hook_manager import BlockAction

    try:
        serena_edit_guard.check(payload)
    except BlockAction:
        return True
    return False


def check() -> bool:
    from hooks import config
    from scripts.swarm import naming
    from scripts.swarm_ledger import ledger_link
    from scripts.swarm_ledger.api import client

    names = cast(Any, naming)
    predecessor, successor, stranger = (naming.build("engineer", "a1b2c3", number) for number in (1, 2, 3))
    branch = names.worktree({"AGENTIHOOKS_AGENT_NAME": predecessor})
    foreign = names.worktree({"AGENTIHOOKS_AGENT_NAME": stranger})
    with TemporaryDirectory(prefix="inherited-deletion-") as temporary:
        folder = Path(temporary)
        primary = folder / "primary"
        root = _tree(folder / "worktrees", primary, branch)
        other = _tree(folder / "worktrees", primary, foreign)
        (primary / "mod.py").write_text("x = 1\n")
        (primary / ".git" / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
        env = {
            "AGENTIHOOKS_HOME": str(folder / "home"),
            "WORKTREE_ROOT": str(folder / "worktrees"),
            "AGENTIHOOKS_SWARM": "isolated-proof",
            "AGENTIHOOKS_SWARM_TASK": "inherited-task",
            "AGENTIHOOKS_AGENT_NAME": successor,
        }
        with patch.dict(os.environ, env, clear=True), patch.object(config, "SERENA_EDIT_GUARD_ENABLED", True):
            record = cast(Any, client).export_file(ledger_link.base(env, "isolated-proof"), "isolated-proof", env)
            record.parent.mkdir(parents=True)
            record.write_text(
                json.dumps(
                    {
                        "generation": 1,
                        "state": {
                            "tasks": [
                                {
                                    "id": "inherited-task",
                                    "claimed_by": successor,
                                    "state": "claimed",
                                    "branch": branch,
                                }
                            ]
                        },
                    }
                )
            )
            if _refused(_payload(primary, root)):
                return False
            refused = [_payload(primary, other), _payload(primary, root / ".." / other.name), _payload(root, primary)]
            for index, target in enumerate((primary, other)):
                link = root / str(index)
                link.symlink_to(target, target_is_directory=True)
                refused.append(_payload(root, link))
            if not all(_refused(payload) for payload in refused):
                return False
            with patch.dict(os.environ, {"AGENTIHOOKS_SWARM_TASK": "next-task"}):
                if not _refused(_payload(primary, root)):
                    return False
            record.write_text("{")
            return _refused(_payload(primary, root))
