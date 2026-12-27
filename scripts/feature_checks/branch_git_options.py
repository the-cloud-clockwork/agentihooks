"""Live check that the installed branch guard reads a git command past git's own options, and judges a commit in the
folder they name. The commands are only classified, never run."""

from collections.abc import Sequence
from unittest import mock

PASSED = (
    "git -C /repo status",
    "git -C '/my repo' switch dev",
    "git -c user.name=x merge origin/main",
    "git -C /on-dev commit -m x",
    "R=/on-dev; git -C $R commit -m x",
)
ANY_FOLDER_FORM = (
    "R=/on-main; git -C $R commit -m x",
    "git -C $(pwd) commit -m x",
    "git --git-dir $(pwd)/.git push origin HEAD",
)
REFUSED = (
    "git -C /repo switch -c x",
    "git -C '/my repo' push origin main",
    "git -c user.name=x merge main",
    "git --git-dir /repo/.git reset --hard main",
    "git -C /on-main commit -m x",
    *ANY_FOLDER_FORM,
)


def _branch(cwd: str, options: Sequence[str] = ()) -> str:
    return "main" if "/on-main" in options else "dev"


def _refused(command: str) -> bool:
    from hooks.context import branch_guard
    from hooks.hook_manager import BlockAction

    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    try:
        branch_guard.check_branch_guard(payload)
        branch_guard.check_commit_on_main(payload)
    except BlockAction:
        return True
    return False


def read_past_git_options() -> bool:
    """Whether the guard refuses each command behind git's own options and passes each allowed one."""
    from hooks.context import branch_guard

    with (
        mock.patch.object(branch_guard, "_has_branch_signal", return_value=False),
        mock.patch.object(branch_guard, "_current_branch", _branch),
    ):
        return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
