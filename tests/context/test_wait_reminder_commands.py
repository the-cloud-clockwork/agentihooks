from typing import Any

import pytest

from hooks.context import swarm_wait_nudge as reminder

FEATURE = "swarm-wait-reminder-real-commands"
WORKER = {
    "AGENTIHOOKS_SWARM": "rig",
    "AGENTIHOOKS_SWARM_TASK": "t7",
    "AGENTIHOOKS_AGENT_NAME": "engineer@123-456",
}


@pytest.mark.feature(FEATURE)
@pytest.mark.parametrize(
    "command",
    [
        "sleep 30",
        "while true; do sleep 30; done",
        "ssh worker 'while true; do sleep 30; done'",
        'echo "$(while true; do sleep 30; done)"',
        'echo "`while true; do sleep 30; done`"',
        "bash -c 'while true; do sleep 30; done'",
        "cat <<'SCRIPT' | bash\nwhile true; do sleep 30; done\nSCRIPT",
        'await tools.exec_command({cmd:"while true; do sleep 30; done"});',
    ],
)
def test_executed_waits_keep_the_reminder(redis: Any, command: str) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert "=== SWARM WAIT ===" in reminder.nudge(payload, environ=WORKER)
