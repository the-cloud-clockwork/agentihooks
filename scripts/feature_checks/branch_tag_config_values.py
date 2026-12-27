"""Live check that the installed branch guard refuses tag sending configuration in every number form Git reads as true and
passes a text command that only prints the words of a Git command. The commands are only classified, never run."""

PASSED = (
    "git config push.followTags 0x0",
    "printf '%s\\n' git config push.followTags true",
    "echo git config remote.origin.mirror true",
)
REFUSED = (
    "git config push.followTags 0x1",
    "git config remote.origin.mirror 1k",
    "git -c push.followTags=1k push origin HEAD",
    "sudo -u root git config push.followTags true",
    "echo git config push.followTags true | ksh",
    "$(echo git config push.followTags true)",
    "echo git config push.followTags true > step; . step",
)


def _refused(command: str) -> bool:
    from hooks.context import branch_guard
    from hooks.hook_manager import BlockAction

    try:
        branch_guard.check_branch_guard({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction as refusal:
        return "Pushing tags is blocked" in str(refusal)
    return False


def read_as_git_does() -> bool:
    """Whether the guard refuses each command that turns tag sending on and passes each harmless one."""
    return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
