"""Live check that the installed branch guard reads a branch or a folder the command puts in a variable, and a folder a
later cd enters. The commands are only classified, never run."""

import tempfile
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

PUSH = "Pushing directly to main/master"
COMMIT = "git commit on 'main' branch"
PASSED = (
    "B=origin/main; git merge $B",
    "W={home}/on-dev; cd $W && git commit -m x",
    "(cd {home}/on-main && git status); git commit -m x",
)
REFUSED = (
    ("B=main; git push origin $B", PUSH),
    ("W={home}/on-main; git -C $W commit -m x", COMMIT),
    ("W={home}/on-main; cd $W && git commit -m x", COMMIT),
    ("true; cd {home}/on-main && git commit -m x", COMMIT),
)


def _branch(cwd: str, options: Sequence[str] = ()) -> str:
    return "main" if any(Path(option).name == "on-main" for option in options) else "dev"


def _refusal(command: str, home: str) -> str:
    from hooks.context import branch_guard
    from hooks.hook_manager import BlockAction

    payload = {"tool_name": "Bash", "tool_input": {"command": command.format(home=home)}, "cwd": f"{home}/on-dev"}
    try:
        branch_guard.check_branch_guard(payload)
        branch_guard.check_commit_on_main(payload)
    except BlockAction as refusal:
        return str(refusal)
    return ""


def read() -> bool:
    """Whether the guard refuses each push to main and commit on main, and passes each allowed command."""
    from hooks.context import branch_guard

    with (
        tempfile.TemporaryDirectory() as home,
        mock.patch.object(branch_guard, "_has_branch_signal", return_value=False),
        mock.patch.object(branch_guard, "_current_branch", _branch),
    ):
        for name in ("on-main", "on-dev"):
            Path(home, name).mkdir()
        return not any(_refusal(command, home) for command in PASSED) and all(
            message in _refusal(command, home) for command, message in REFUSED
        )
