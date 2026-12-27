"""Live check that the installed hooks open the question tool on a prompt the operator typed in a master pane, keep it
open past an automated prompt and a mention of both switch phrases, and shut it at the end of his turn, asked over a
state home of its own."""

import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SESSION = "probe-operator-typed-turn"
MENTION = "is it the bug we had with operator on and operator off?"
LONG_TURN_S = 200


def _seen(name: str, task: str) -> list[tuple[bool, bool]]:
    """Whether the question tool opens and whether he counts as present 200 seconds on, after each step of a pane."""
    from hooks import config, hook_manager
    from hooks.context import master_question, operator_mode

    manager, presence = cast(Any, hook_manager), cast(Any, operator_mode)

    def state() -> tuple[bool, bool]:
        asked = manager._operator_question({"session_id": SESSION, "tool_name": presence.QUESTION_TOOL})
        return not asked, presence.present(SESSION, now=time.time() + LONG_TURN_S)

    def after(prompt: str, typed: bool) -> tuple[bool, bool]:
        presence.notice({"session_id": SESSION, "prompt": prompt}, typed)
        return state()

    with TemporaryDirectory() as folder:
        pane = {
            "AGENTIHOOKS_HOME": folder,
            "LEDGER_DIR": folder,
            "AGENTIHOOKS_SWARM": "probe",
            "AGENTIHOOKS_SWARM_TASK": task,
            "AGENTIHOOKS_AGENT_NAME": name,
            "AGENTIHOOKS_INBOX_QUIET_S": "180",
        }
        with (
            patch.dict(os.environ, pane),
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
            patch.object(master_question, "_record"),
        ):
            steps = [after("operator on", False), after("Why is it slow?", True)]
            steps += [after("nudge", False), after(MENTION, True)]
            presence.end_turn({"session_id": SESSION})
            return [*steps, state(), after("nudge", False)]


def holds() -> bool:
    """Whether his turn opens a master pane from his prompt to its end, and never a worker pane."""
    shut, opened = (False, False), (True, True)
    master, worker = _seen("master@probe", "master"), _seen("engineer@probe", "probe")
    return master == [shut, opened, opened, opened, shut, shut] and worker == [shut] * 6
