import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts.profiles import binding
from scripts.swarm import naming

NAME = naming.build("engineer", "323133", 1)
SESSION = NAME
SLUG = cast(Any, naming).proof_slug({"AGENTIHOOKS_AGENT_NAME": NAME, "AGENTIHOOKS_SWARM_TASK": "launch-text"})
LAUNCH = f"{binding.PROMPT}\n\nRead the assigned task and continue."
HIS = "Keep the complete words I type.\nInclude this second line and its punctuation!"


def left_out() -> bool:
    from hooks import hook_manager
    from hooks.context import account_sessions, operator_words

    hooks = cast(Any, hook_manager)
    with TemporaryDirectory() as folder:
        environ = {
            "HOME": folder,
            "PATH": os.defpath,
            "AGENTIHOOKS_HOME": folder,
            "AGENTIHOOKS_TARGET": "claude",
            "AGENTIHOOKS_AGENT_NAME": NAME,
            "AGENTIHOOKS_SWARM": SLUG,
        }
        with (
            patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
            patch.object(operator_words, "_shared", return_value=None),
            patch.object(operator_words, "_writes_shared", return_value=False),
            patch.dict(os.environ, environ, clear=True),
        ):
            for arguments in (("--", LAUNCH), ("--resume", SESSION, "--", LAUNCH)):
                process = subprocess.Popen([sys.executable, "-c", "input()", *arguments], stdin=subprocess.PIPE)
                try:
                    with patch.object(account_sessions, "agent_pid", return_value=process.pid):
                        if hooks._operator_words({"session_id": SESSION, "prompt": LAUNCH}):
                            return False
                        with cast(Any, operator_words)._store() as connection:
                            if connection.execute("SELECT words FROM entries").fetchall():
                                return False
                        if "--resume" in arguments:
                            if not hooks._operator_words({"session_id": SESSION, "prompt": HIS}):
                                return False
                            with cast(Any, operator_words)._store() as connection:
                                words = connection.execute("SELECT words FROM entries ORDER BY id").fetchall()
                            return words == [(HIS,)] and operator_words.message(NAME, HIS) == HIS
                finally:
                    process.communicate(b"\n")
    return False
