def wait_reminder_real_commands() -> bool:
    from collections.abc import Callable
    from unittest.mock import patch

    from hooks.context import swarm_wait_nudge as reminder
    from scripts.swarm import naming

    env = {
        "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "323133", 1),
        "AGENTIHOOKS_SWARM_TASK": "wait-reminder-real-commands",
    }
    proof_slug: Callable[[dict[str, str]], str] = getattr(naming, "proof_slug")
    env["AGENTIHOOKS_SWARM"] = proof_slug(env)
    commands = (
        "agentihooks msg send engineer 'Example: while true; do sleep 30; done'",
        "while true; do sleep 30; done",
        "ssh worker 'while true; do sleep 30; done'",
        'echo "$(while true; do sleep 30; done)"',
    )
    with patch.object(reminder, "declared_wait", return_value=None):
        notices = [
            reminder.nudge({"tool_name": "Bash", "tool_input": {"command": command}}, environ=env)
            for command in commands
        ]
    return notices[0] == "" and all("=== SWARM WAIT ===" in notice for notice in notices[1:])


check = wait_reminder_real_commands
