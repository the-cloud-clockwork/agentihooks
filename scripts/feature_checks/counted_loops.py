"""Live check that the installed guard refuses an engineer a counted loop over GitHub check status and passes the
commands that read it once. The commands are only read by the guard, never run."""

import os
from unittest import mock

ENGINEER = {
    "AGENTIHOOKS_SWARM": "probe",
    "AGENTIHOOKS_AGENT_NAME": "engineer@abc123-0001",
    "AGENTIHOOKS_SWARM_TASK": "",
}
REFUSED = (
    "for i in $(seq 1 60); do gh pr checks 7; sleep 30; done",
    "for i in 1 2 3; do o=''; for r in 7 8; do o=\"$o $(gh run view $r --json status)\"; done; sleep 20; done",
    "for i in 1 2 3; do [ \"$(gh run view 7 --json status --jq '(.status)')\" = completed ] && break; sleep 30; done",
    "for i in 1 2 3; do gh run list --branch b --json status; sleep 30; done",
)
PASSED = (
    "gh pr checks 7",
    "for p in 7 8; do gh pr checks $p; sleep 2; done",
    "gh run list --branch b --json status",
)


def _refused(command: str) -> bool:
    from hooks.context import swarm_wait_nudge
    from hooks.hook_manager import BlockAction

    try:
        swarm_wait_nudge.check_github_watch({"tool_name": "Bash", "tool_input": {"command": command}})
    except BlockAction:
        return True
    return False


def refused() -> bool:
    """Whether the guard refuses each repeated read and passes each single one."""
    with mock.patch.dict(os.environ, ENGINEER):
        return all(map(_refused, REFUSED)) and not any(map(_refused, PASSED))
