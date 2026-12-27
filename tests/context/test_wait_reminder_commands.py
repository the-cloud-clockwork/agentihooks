from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import swarm_wait_nudge as reminder
from scripts.swarm import naming
from tests.store_double import StoreDouble

WORKER = {
    "AGENTIHOOKS_SWARM": "rig",
    "AGENTIHOOKS_SWARM_TASK": "t7",
    "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "323133", 1),
}


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> StoreDouble:
    fake = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: SimpleNamespace(redis=fake))
    return fake


@pytest.mark.feature("swarm-wait-reminder-real-commands")
@pytest.mark.parametrize(
    "command",
    [
        "sleep 30",
        'sleep "30"',
        'gh pr checks 7 "--watch"',
        "cat <<TEXT\n$(while true; do sleep 30; done)\nTEXT",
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


@pytest.mark.feature("swarm-wait-reminder-real-commands")
@pytest.mark.parametrize(
    "command",
    [
        "agentihooks msg send engineer 'Example: while true; do sleep 30; done'",
        "git commit -m 'Describe the loop; sleep 30; done'",
        "printf '%s\\n' 'while true; do sleep 30; done'",
        "cat <<'TEXT'\nwhile true; do sleep 30; done\nTEXT",
        "cat <<TEXT\nwhile true; do sleep 30; done\nTEXT",
        'echo "A reminder example; sleep 30"',
        "cat <<TEXT\n$(echo 'A reminder example; sleep 30')\nTEXT",
    ],
)
def test_quoted_wait_text_keeps_the_reminder_quiet(redis: Any, command: str) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    assert reminder.nudge(payload, environ=WORKER) == ""


@pytest.mark.feature("swarm-wait-reminder-real-commands")
def test_fresh_check_observes_quoted_and_executed_waits() -> None:
    from scripts.feature_checks.registered import wait_reminder_real_commands
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["wait-reminder-real-commands"] is wait_reminder_real_commands.check
    assert wait_reminder_real_commands.check()
