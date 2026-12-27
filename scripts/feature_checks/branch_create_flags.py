"""Live check that the installed branch guard finds the create flag among all flags of git switch and git checkout, and
passes a switch to a branch that exists. The commands are only classified, never run."""

from unittest import mock

PASSED = (
    "git switch dev",
    "git switch -q dev",
    "git checkout -- -b",
)
REFUSED = (
    "git switch -q -c x",
    "git switch -qc x",
    "git switch -cx",
    "git switch --quiet --create x",
    "git checkout -q -b x",
    "git checkout --quiet --orphan x",
)


def _refused(command: str) -> bool:
    from hooks.context import branch_guard
    from hooks.hook_manager import BlockAction

    try:
        branch_guard.check_branch_guard({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction as refusal:
        return "branch creation is disabled" in str(refusal)
    return False


def found_in_any_order() -> bool:
    """Whether the guard refuses each new branch and passes each switch, with no branch signal set."""
    from hooks.context import branch_guard

    with mock.patch.object(branch_guard, "_has_branch_signal", return_value=False):
        return not any(map(_refused, PASSED)) and all(map(_refused, REFUSED))
