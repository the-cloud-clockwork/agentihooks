"""Live check that the installed branch guard judges Git commands in text a shell runs and leaves text that is only data
alone. The commands are only classified, never run."""

from unittest import mock

PASSED = (
    "git commit -m 'why git tag v1 is refused'",
    "grep -rn 'git push origin main' docs",
    "echo 'git tag v1'; bash build.sh",
    "sh notify.sh 'git push origin main went through'",
    "git commit -m 'after git tag v1' && echo 'ls' | bash",
    "echo 'cd /tmp && git status' | bash",
)
REFUSED = (
    "echo 'git tag v1' | bash",
    "cat <<'E' | bash\ngit push origin main\nE",
    "bash <<< 'git push origin main'",
    "eval 'git push --force origin dev'",
    "bash -c 'git -C /on-main commit -m x'",
    "echo 'git -C /on-main commit -m x' | sh",
)


def _branch(cwd: str, options: tuple[str, ...] | list[str] = ()) -> str:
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


def judged_as_a_command() -> bool:
    """Whether the guard refuses each Git command a shell runs from text and passes each text that is only data."""
    from hooks.context import branch_guard

    with mock.patch.object(branch_guard, "_current_branch", _branch):
        return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
