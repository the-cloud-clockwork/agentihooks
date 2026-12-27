"""Live check that what the operator types in a named session with no swarm reaches the shared store of his words, and
that the prompt an agent was launched with does not, asked of the installed prompt hook with stores of its own."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

NAME = "probe-outside"
LAUNCH = "You are a probe agent, read this launch prompt"
TYPED = "typed by hand in a session with no swarm"


def shared() -> bool:
    """Whether his two prompts, and only they, stand in the shared store."""
    from hooks.context import account_sessions, operator_words
    from scripts.events import memory

    store = memory.open_bus(memory.BusConfig()).state(operator_words.BUCKET)
    environ = {"AGENTIHOOKS_AGENT_NAME": NAME}
    agent = subprocess.Popen([sys.executable, "-c", "input()", "--", LAUNCH], stdin=subprocess.PIPE)
    try:
        with (
            TemporaryDirectory() as folder,
            patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
            patch.object(account_sessions, "agent_pid", return_value=agent.pid),
            patch.object(operator_words, "_SHARED", [store]),
            patch.object(operator_words, "_writes_shared", return_value=True),
            patch.dict(os.environ, {"AGENTIHOOKS_TARGET": "claude"}),
        ):
            for prompt in (TYPED, LAUNCH, f"{TYPED} again"):
                operator_words.typed({"session_id": "probe", "prompt": prompt}, environ)
            rows: list[dict[str, Any]] = cast(Any, operator_words)._shared_rows(NAME)
    finally:
        agent.communicate(b"\n")
    return sorted(str(row["words"]) for row in rows) == [TYPED, f"{TYPED} again"]
