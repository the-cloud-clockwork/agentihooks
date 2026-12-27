"""Live check that a text an agent sends into a pane is not filed as the operator's words, and that what he types there
is, also when he repeats that text, asked of the installed hooks with a words file of their own."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

NAME, PANE = "probe-pane", "w1:p1"
SENT = "read the handoff and go on with the drill"
HIS = "stop the drill and tell me what runs"


def left_out() -> bool:
    """Whether the sent text is left out once, and his words and his repeat of that text are filed."""
    from hooks import hook_manager
    from hooks.context import operator_words

    hooks = cast(Any, hook_manager)

    def files(prompt: str) -> bool:
        said = hooks._operator_words({"session_id": "probe", "prompt": prompt})
        return bool(said) and operator_words.message(NAME, prompt) == prompt

    with TemporaryDirectory() as folder:
        environ = {
            "HOME": folder,
            "PATH": os.defpath,
            "AGENTIHOOKS_HOME": folder,
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_AGENT_NAME": NAME,
            "HERDR_PANE_ID": PANE,
        }
        command = f'herdr agent prompt {PANE} "{SENT}"'
        with (
            patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
            patch.object(operator_words, "_shared", return_value=None),
            patch.object(operator_words, "_writes_shared", return_value=False),
            patch.dict(os.environ, environ, clear=True),
        ):
            hooks._check_shell_guards(
                {"session_id": "sender", "tool_name": "Bash", "tool_input": {"command": command}, "cwd": folder}
            )
            return not files(SENT) and not operator_words.message(NAME, SENT) and files(HIS) and files(SENT)
